---
name: fix-verifier
modes: diff
when: fix-claim
max_turns: 30
---
Whether this change really fixes what it says it fixes. Its claims (commit messages, PR text, and the text of the issues
and review comments it names) are given at the end of this brief. For each claim, trace the failing case from the issue or comment through the code after this
change and say whether it now gives the right result. Flag a claim the change does not fix, fixes only for the example
in the issue but not the general case, or fixes by hiding the symptom (catching and dropping the error, weakening a test
or an assertion, updating a snapshot to the wrong output); a fix with no test that fails without it; and a fix that
breaks a nearby case the issue did not mention. Comment on nothing that is not a claim.
