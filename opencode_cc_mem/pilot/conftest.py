"""The pilot template is data, not a test tree.

Without this, a bare ``pytest`` from the code root would collect the
template's failing tests and report them as suite failures.
"""

collect_ignore_glob = ["goal-pilot/*"]
