# Goal: goal-pilot

A small scratch lane for the G5 live pilot of goal mode.

`src/textstats.py` holds three bugs. `tests/test_textstats.py` has four tests;
three fail. The pilot goal is to make all four pass by editing only
`src/textstats.py`.

This lane is not a product. It exists so the goal loop can run one real
round under the real proposer, the real change executor and human approval.
