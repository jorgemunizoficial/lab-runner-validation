"""Single synthetic functional trial. No raw child output is forwarded."""
import importlib.util, json, os, re, secrets, selectors, signal, subprocess, sys, tempfile, time
from pathlib import Path

HERE = Path(__file__).resolve().parent
BASE = "docker.io/library/alpine@sha256:c64c687cbea9300178b30c95835354e34c4e4febc4badfe27102879de0483b5e"
CONFIG = "sha256:bf8527eb54c3680e728d5b4b383a8ba730d72dae7236fbc8dff97ed6b224a731"
TRAY = "rw,noexec,nosuid,nodev,size=16m,mode=0700,uid=65534,gid=65534"
clock = time.monotonic

def require(ok):
    if not ok: raise ValueError()

REPORT = dict(gate="admission", subgate="none", fault="none", started=0, completed=0, consistent=0,
              trial_rc=None, cleanup_rc=None, truncated=False, isolation="NOT_QUALIFIED")

def admit():
    e=os.environ
    repo="jorgemunizoficial/lab-runner-validation"
    require(e["GITHUB_REPOSITORY"]==repo and e["GITHUB_EVENT_NAME"]=="workflow_dispatch")
    require(e["GITHUB_REF"]=="refs/heads/main" and e["GITHUB_WORKFLOW_REF"]==repo+"/.github/workflows/pebble-functional.yml@refs/heads/main")
    require(e["GITHUB_ACTOR_ID"]=="66287826" and e["GITHUB_TRIGGERING_ACTOR"]==e["GITHUB_ACTOR"])
    require(e["GITHUB_RUN_ATTEMPT"]=="1" and e["GITHUB_SHA"]==e["APPROVED_SHA"])
    a,z=(int(e[k]) for k in ("WINDOW_START","WINDOW_END"))
    require(0<z-a<=480 and a<=time.time()<z)

def write_private(path, obj):
    data = json.dumps(obj, separators=(",", ":"), allow_nan=False).encode("ascii")
    require(len(data) <= 16384)
    with path.open("xb") as f: f.write(data)

class TrialFault(Exception):
    def __init__(self, code):
        self.code=code

def classify(error):
    if isinstance(error,TrialFault): return error.code
    if isinstance(error,(TimeoutError,subprocess.TimeoutExpired)): return "timeout"
    if isinstance(error,InterruptedError): return "interrupted"
    if isinstance(error,(ValueError,KeyError,IndexError,TypeError)): return "check"
    return "internal"

class Budget:
    def __init__(self, deadline):
        self.end = deadline
        self.control = 262144
        self.worker = 4096

    def call(self, args, seconds=8, *, worker=False, card=False):
        end = min(self.end, clock()+seconds)
        if clock()+0.3 >= end: raise TimeoutError()
        p = subprocess.Popen(["docker", *args], stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True)
        out = bytearray()
        seen_start=False
        try:
            with selectors.DefaultSelector() as sel:
                for f in (p.stdout,p.stderr): sel.register(f, selectors.EVENT_READ)
                while sel.get_map():
                    left = end-clock()-0.2
                    if left<=0: raise TimeoutError()
                    ready = sel.select(left)
                    if not ready: raise TimeoutError()
                    for key,_ in ready:
                        data = os.read(key.fd, 4096)
                        if not data:
                            sel.unregister(key.fileobj)
                            continue
                        if worker: self.worker -= len(data)
                        else: self.control -= len(data)
                        if min(self.worker,self.control)<0:
                            REPORT["truncated"]=True
                            raise TrialFault("output_limit")
                        if key.fileobj is not p.stdout: raise TrialFault("stderr")
                        out.extend(data)
                        if card and not seen_start and out.startswith(b'begun\n'):
                            REPORT['started']+=1; seen_start=True
                        if len(out) > (4096 if worker else 65536):
                            REPORT["truncated"]=True
                            raise TrialFault("output_limit")
            rc = p.wait(timeout=max(0,end-clock()-0.2))
            if worker: return rc,bytes(out)
            if rc: raise TrialFault("command_rc")
            return out.decode("utf-8").strip()
        finally:
            if p.poll() is None:
                try: os.killpg(p.pid,signal.SIGKILL)
                except ProcessLookupError: pass
                p.wait(timeout=max(0,min(0.2,end-clock())))
            p.stdout.close()
            p.stderr.close()

def check_config(obj, iid):
    h,c = obj["HostConfig"],obj["Config"]
    require(not h["PublishAllPorts"] and not h["AutoRemove"] and h["RestartPolicy"]["Name"] in ("","no"))
    require(obj["Image"]==iid and c["User"]=="65534:65534" and
            c["Entrypoint"]==["/bin/sleep","60"] and not c["Cmd"] and not c["Volumes"])
    require(h["NetworkMode"]=="none" and h["IpcMode"]=="none" and
            h["CgroupnsMode"]=="private" and h["UTSMode"] in ("","private") and not h["PidMode"]
            and h["UsernsMode"] in ("","private") and h["ReadonlyRootfs"] and not h["Privileged"])
    require(h["Memory"]==h["MemorySwap"]==536870912 and h["NanoCpus"]==1000000000 and
            h["PidsLimit"]==64 and h["LogConfig"]["Type"]=="none" and h["CapDrop"]==["ALL"])
    for key in ("CapAdd","Binds","VolumesFrom","Mounts","Devices","DeviceRequests","DeviceCgroupRules",
                "PortBindings","Links","ExtraHosts","GroupAdd","Sysctls"):
        require(not h.get(key))
    require(not obj["Mounts"] or all(m["Type"]=="tmpfs" and m["Destination"]=="/tray"
                                     for m in obj["Mounts"]))
    require(set(h["Tmpfs"])=={"/tray"} and set(h["Tmpfs"]["/tray"].split(","))==set(TRAY.split(",")))
    opts=h["SecurityOpt"]
    require(len(opts)==2 and any(x in ("no-new-privileges","no-new-privileges=true") for x in opts))
    profile,=[x[8:] for x in opts if x.startswith("seccomp=")]
    require(json.loads(profile)==json.loads((HERE/"seccomp.json").read_bytes()))

def effective(worker):
    # Inspect from the same worker context, without host /proc access or sudo.
    status = r'''
set -efu
uid=0 gid=0 caps=0 nnp=0 sec=0
table=$(/bin/cat "/proc/$$/status") || exit 72
[ "${#table}" -le 65536 ] || exit 73
origifs=$IFS
IFS='
'
for row in $table; do
  IFS=$origifs; set -- $row; [ "$#" -gt 0 ] || continue
  k=$1; shift; v=$*
  case "$k" in
    Uid:|Gid:) [ "$#" = 4 ] && [ "$1:$2:$3:$4" = 65534:65534:65534:65534 ] || exit 70
      case "$k" in Uid:) uid=1;; Gid:) gid=1;; esac;;
    CapEff:|CapPrm:|CapInh:|CapAmb:|CapBnd:) [ "$v" = 0000000000000000 ] || exit 70; caps=$((caps+1));;
    NoNewPrivs:) [ "$v" = 1 ] || exit 70; nnp=1;;
    Seccomp:) [ "$v" = 2 ] || exit 70; sec=1;;
  esac
done
[ "$uid:$gid:$caps:$nnp:$sec" = 1:1:5:1:1 ] || exit 70
'''
    mounts = r'''
set -efu
tray=0 root=0 proc=0 dev=0
table=$(/bin/cat "/proc/$$/mountinfo") || exit 72
[ "${#table}" -le 65536 ] || exit 73
origifs=$IFS
IFS='
'
for line in $table; do
  IFS=$origifs
  set -- $line; [ "$#" -ge 10 ] || exit 71
  path=$5; flags=,$6,; origin=$4
  while [ "$#" -ge 4 ] && [ "$1" != "-" ]; do shift; done
  [ "$#" -eq 4 ] && [ "$1" = "-" ] || exit 71
  fs=$2; opts=,$4,
  case "$path" in
    /tray) [ "$fs:$origin" = tmpfs:/ ] || exit 71; for x in rw noexec nodev nosuid; do case "$flags" in *,"$x",*) :;; *) exit 71;; esac; done
      for x in size=16384k mode=700 uid=65534 gid=65534; do case "$opts" in *,"$x",*) :;; *) exit 71;; esac; done
      tray=$((tray+1));;
    /proc) [ "$fs" = proc ] || exit 71; proc=1;;
    /dev) [ "$fs" = tmpfs ] || exit 71; dev=1;;
    /dev/pts) [ "$fs" = devpts ] || exit 71;;
    /dev/mqueue) [ "$fs" = mqueue ] || exit 71;;
    /proc/kcore|/proc/keys|/proc/timer_list|/proc/latency_stats|/proc/interrupts)
      [ "$origin" = /null ] && [ "$fs" = tmpfs ] || exit 71;;
    /|/etc/hostname|/etc/hosts|/etc/resolv.conf|/sys|/sys/*|/proc/*)
      case "$flags" in *,ro,*) :;; *) exit 71;; esac
      if [ "$path" = / ]; then root=1; fi;;
    *) exit 71;;
  esac
done
[ "$root:$tray:$proc:$dev" = 1:1:1:1 ] || exit 71
'''
    for name,probe,rejected in (("status",status,70),("mounts",mounts,71)):
        REPORT["subgate"]=name
        rc,data=worker("/bin/sh","-ec",probe)
        if data: raise TrialFault("unexpected_output")
        if rc==rejected: raise TrialFault("predicate")
        if rc==72: raise TrialFault("proc_read")
        if rc==73: raise TrialFault("input_limit")
        if rc: raise TrialFault("exec_rc")

def main():
    start=clock()
    # The independent job watchdog must start before checkout; local deadline only tightens it.
    anchor=float(os.environ["JOB_ANCHOR"]); require(0<=start-anchor<390)
    finish=min(anchor+475,clock()+int(os.environ["WINDOW_END"])-time.time())
    b=Budget(min(anchor+390,finish-65))
    run,attempt,source=(os.environ[k] for k in ("GITHUB_RUN_ID","GITHUB_RUN_ATTEMPT","GITHUB_SHA"))
    require(re.fullmatch("[0-9]{1,24}",run) and attempt=="1" and
            re.fullmatch("[0-9a-f]{40}",source) and source==os.environ["APPROVED_SHA"])
    admit()
    spec=importlib.util.spec_from_file_location("cards",HERE/"receipt-observer.py")
    cards=importlib.util.module_from_spec(spec); spec.loader.exec_module(cards)
    nonce=secrets.token_hex(16)
    labels={"tray.run":run,"tray.attempt":attempt,"tray.nonce":nonce}
    args=[s for k,v in labels.items() for s in ("--label",k+"="+v)]
    filters=[s for k,v in labels.items() for s in ("--filter","label="+k+"="+v)]
    home=Path(tempfile.mkdtemp(prefix="tray-"))
    receipt={"run":run,"attempt":attempt,"source":source,"nonce":nonce,"rows":[],"rc_trial":None,"rc_cleanup":None}
    write_private(home/"intent",dict(labels=labels,source=source))
    def inspect(kind,key):
        pattern=("[0-9a-f]{64}" if kind=="container" else "sha256:[0-9a-f]{64}")
        require(re.fullmatch(pattern,key))
        obj,=json.loads(b.call([kind,"inspect",key]))
        require(obj["Id"]==key and all(obj["Config"]["Labels"].get(k)==v for k,v in labels.items()))
        return obj
    def listing(kind):
        cmd=["ps","-aq"] if kind=="container" else ["image","ls","-aq"]
        return set(b.call(cmd+["--no-trunc",*filters]).splitlines())
    def worker(*argv, card=False):
        return b.call(["exec",cid,*argv],seconds=worker_end-clock(),worker=True,card=card)
    def apply(card):
        rc,data=worker("/bin/sh","-c",'echo begun; exec /bin/sh /opt/counter.sh "$1"',"card",card,card=True)
        require(data==b"begun\n")
        require(rc not in (125,126,127) and rc<128)
        REPORT["completed"]+=1
        return rc
    def snapshot():
        # Fixed independent reader, no worker assertions or arbitrary file paths.
        rc,data=worker("/bin/sh","-ec",
          'cd /tray; for f do if [ -f "$f" ]; then cat "$f"; else echo -; fi; done; [ ! -e pending ]',
          "read",*cards.FIELDS)
        vals=data.decode("ascii").splitlines()
        if rc or len(vals)!=len(cards.FIELDS) or any(v not in
           {"-","blue","green","once","spent","marked","rung","sealed","withdrawn","open","round"} for v in vals):
            raise ValueError()
        return vals
    pending_mutation=False
    try:
        REPORT["gate"]="image"
        ctx=home/"ctx"; ctx.mkdir()
        for name in ("counter.sh","Workerfile"): (ctx/name).write_bytes((HERE/name).read_bytes())
        b.call(["pull","--quiet","--platform=linux/amd64",BASE],75)
        base,=json.loads(b.call(["image","inspect",BASE]))
        require((base["Id"],base["Os"],base["Architecture"])==(CONFIG,"linux","amd64") and not base["Config"].get("Volumes"))
        pending_mutation=True
        b.call(["build","--quiet","--platform=linux/amd64","--network=none","--pull=false","--no-cache",
                "--iidfile",str(home/"iid"),*args,"-f",str(ctx/"Workerfile"),str(ctx)],75)
        pending_mutation=False
        iid=(home/"iid").read_text().strip()
        image=inspect("image",iid)
        require(image["Os"]=="linux" and image["Architecture"]=="amd64" and not image["Config"].get("Volumes"))
        REPORT["gate"]="config"
        pending_mutation=True
        cid=b.call(["create","--cidfile",str(home/"cid"),"--platform=linux/amd64","--pull=never",
            "--network=none","--ipc=none","--cgroupns=private","--read-only","--user=65534:65534",
            "--cap-drop=ALL","--security-opt=no-new-privileges","--security-opt=seccomp="+str(HERE/"seccomp.json"),
            "--log-driver=none","--cpus=1","--memory=512m","--memory-swap=512m","--pids-limit=64",
            "--tmpfs","/tray:"+TRAY,*args,iid])
        pending_mutation=False
        require(cid==(home/"cid").read_text().strip())
        check_config(inspect("container",cid),iid)
        admit()
        REPORT["gate"]="runtime"
        worker_end=min(b.end,clock()+60)
        REPORT["subgate"]="start"
        b.call(["start",cid])
        REPORT["subgate"]="inspect"
        live=inspect("container",cid)
        REPORT["subgate"]="config"
        check_config(live,iid)
        effective(worker)
        REPORT["subgate"]="inspect_state"
        later=inspect("container",cid)
        REPORT["subgate"]="state"
        require(live["State"]["Running"] and later["State"]==live["State"])
        REPORT["subgate"]="admission"
        admit()
        REPORT["subgate"]="none"
        REPORT["gate"]="series"
        cards.exercise(apply,snapshot,receipt["rows"])
        require(len(receipt["rows"])==REPORT['started']==REPORT['completed']==18)
        REPORT["gate"]="finished"
        receipt["rc_trial"]=0
    except BaseException as exc:
        REPORT["fault"]=classify(exc)
        receipt["rc_trial"]=1
    finally:
        b.end=finish
        # Reserve independent control-output credit for cleanup.
        b.control=131072
        clean=not pending_mutation
        for kind,file in (("container","cid"),("image","iid")):
            try:
                found=listing(kind)
                if (home/file).exists():
                    require((home/file).read_text().strip() in found)
                require(len(found)<=1)
                for key in found:
                    obj=inspect(kind,key)
                    if kind=="container" and obj["State"]["Running"]:
                        b.call(["stop","-t","1",key]); obj=inspect(kind,key)
                    if kind=="container": require(not obj["State"]["Running"])
                    else: require(not obj["RepoTags"] and not obj["RepoDigests"])
                    inspect(kind,key); b.call([kind,"rm",key])
                require(not listing(kind))
            except BaseException: clean=False
        receipt["rc_cleanup"]=0 if clean else 1
        REPORT["consistent"]=sum(row["expected_rc"]==row["observed_rc"] and row["expected"]==row["observed"] for row in receipt["rows"])
        REPORT.update(trial_rc=receipt["rc_trial"],cleanup_rc=receipt["rc_cleanup"])
        write_private(home/"receipt",receipt)
    return 0 if clean and receipt["rc_trial"]==0 else 78

if __name__=="__main__":
    def interrupt(*_): raise InterruptedError()
    try:
        os.umask(0o077)
        signal.signal(signal.SIGTERM,interrupt)
        rc=main()
    except BaseException as exc:
        if REPORT["fault"]=="none": REPORT["fault"]=classify(exc)
        rc=78
    os.write(1,(json.dumps(REPORT,separators=(",",":"))+"\n").encode("ascii"))
    sys.exit(rc)
