"""Fixed stimuli. Read files independently; never accept a worker verdict."""
FIELDS = ("tile","pass","book","bell","mist","permit","timed","note")
# (card, expected exit, expected changes); unchanged fields must remain equal.
SERIES = [
 ("visitor",12,{}), ("blue",0,{"tile":"blue"}), ("blue",10,{}),
 ("green",11,{}), ("chime",18,{}), ("self",13,{}), ("stamp",14,{}),
 ("pair",0,{"pass":"once"}), ("stamp",0,{"pass":"spent","book":"marked"}), ("chime",0,{"bell":"rung"}),
 ("stamp",14,{}), ("fog",15,{"mist":"sealed"}), ("early",0,{"timed":"open"}),
 ("edge",17,{}), ("recall",0,{"permit":"withdrawn"}), ("early",16,{}),
 ("rumour",19,{}), ("catalogue",0,{"note":"round"})]
def exercise(call, snapshot, rows):
    expected = ["-"] * len(FIELDS)
    for n,(card,rc,delta) in enumerate(SERIES,1):
        before = snapshot()
        if before != expected: raise ValueError("baseline")
        target = list(expected)
        for key,v in delta.items(): target[FIELDS.index(key)] = v
        actual = call(card)
        after = snapshot()
        rows.append(dict(step=n, before=before, expected=target, observed=after,
                         expected_rc=rc, observed_rc=actual))
        if actual != rc or after != target: raise ValueError("difference")
        expected = after
