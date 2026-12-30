# Third-Party Notices

This repository includes files or design references derived from the following third-party projects:

## setsuna-engine / Diphylleia-v1.1-flash (MIT / Apache-2.0)
- `app/setsuna_client.py` interfaces with `setsuna-engine` (`https://github.com/esehehelp/setsuna-ime`, MIT License) and `Diphylleia-v1.1-flash` (Apache-2.0) via local stdio JSONL.
- Neither the `setsuna-engine` binary nor the model weights are bundled in this repository.

## shunti_engine (MIT License)
- `app/shunti/shunti_server.cpp` interfaces with `shunti_engine` (MIT License, Copyright (c) 2026 shuntilettuce).
- Full license text: `app/shunti/LICENSE_shunti_engine_MIT.txt`.
- Neither the `shunti_engine` source code nor its prebuilt binaries / model data are bundled in this repository.

## Mozc / MozKey (BSD-3-Clause)
- `app/chaski_guards.py` reimplements guard penalty categories inspired by MozKey (`https://github.com/koyasi777/mozkey`) and Mozc (`https://github.com/google/mozc`).
- `app/dicts/chaski_pos_sets.json` and `app/dicts/chaski_nonfinal_lids.txt` contain POS ID classifications extracted from Mozc's `id.def` (BSD-3-Clause, Copyright 2010-2021 Google Inc.).
- Full attribution and BSD-3-Clause text: `app/NOTICE_guards.txt`.

## External Models & Dictionaries (Not Bundled)
This repository does not bundle dictionary databases, connection cost tables, or neural language models (`llama-server`, `nagamochi`, `shunti`, etc.). Obtain them separately under their respective licenses if you build and run the IME.
