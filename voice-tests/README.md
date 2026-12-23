# Approved voice tests

voiceregress tests (`*.yaml`) that a person has approved go here; CI replays every approved transcript test on each push
and pull request (spec 014). Text only: no audio clips, and a call's address and number are the made-up ones or redacted.
Approve with `voiceregress approve <test> --by "<name>"` after reading the test.
