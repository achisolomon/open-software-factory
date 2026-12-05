| ID | Alert | Decision | Status | Note |
|---|---|---|---|---|
| AL-01 | `[P2] storage_ttl_lag` | tile | approved | The lag is inside the vendor's 24 h window and expired data is never read. |
| AL-02 | `[P1] http_static_4xx GT 0` | merge | approved | Crawler 404s affect no customer. The count goes to a tile and the real symptom is the probe. |
| AL-03 | `[P2] home page probe failed` | retune | in-review (Architect) | Alert after 2 failed runs in a row. The Architect section is missing. |
| AL-04 | `[P1] Scheduled sends are failing` | keep | approved | Real failures that on-call acted on. |
