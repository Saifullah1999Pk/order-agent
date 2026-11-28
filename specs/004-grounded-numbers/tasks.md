# Tasks: 004 grounded numbers

Details for each task are in `plan.md`.

- [ ] T1 Domain-free spoken-number reader `model/spoken_numbers.py` (`amounts_in`). Tests: `tests/test_spoken_numbers.py`.
- [ ] T2 `OrderSession(listen=True)` refuses an unheard price, non-zero fee or tax, or total (G3, G4). Tests: `tests/test_grounded_numbers.py`, with replays of 162239, 155954 and 181447.
- [ ] T3 `CallController` turns listening on; restaurant lines feed `hear`. Tests: `tests/test_controller_grounding.py`.
- [ ] T4 Voice-head `RestaurantTextObserver` for `RTVISendTextFrame` (G1). Tests: `tests/test_voice_listener.py`.
- [ ] T5 README, plus live verification with the local judge (wrong refusals counted).
- [ ] T6 Judged run (`gpt-oss-120b`), together with spec 003's T004, when the budget allows.
