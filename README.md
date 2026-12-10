# Night Watch — BYTE CITY AI Hackathon (RUET CSE Fest 2K27)

**Team:** G. M. Rashidul Islam Rahat · Nafiz Mahmud Fardin · Fahim Shahryer Sizan

Real-time fraud rule engine. `GET /health`, `POST /decide`.

- `app/main.py` — validation, per-session ordering (out-of-order buffer, 1500 ms gap give-up, STALE_SEQ),
  idempotent duplicates, PAYLOAD_MISMATCH, ledger (debit / hold / credit / internal), hold capacity per Dhaka hour,
  freeze, analyst verdicts, confirmed-fraud payees.
- `app/engine.py` — every keyword-table feature and built-in fact, strict typed operators, rule evaluation.
- `app/compiler.py` — spoken English rule → exact JSON rule via an LLM (any OpenAI-compatible API),
  temperature 0, validated, cached by text, compiling starts the moment a ruleset arrives.

## Run
```
pip install -r requirements.txt
export LLM_API_KEY=...  LLM_BASE_URL=https://api.openai.com/v1  LLM_MODEL=gpt-4.1-mini
uvicorn app.main:app --port 8000 --workers 1
python tests/replay.py Night_Watch_Night_0.json      # Night 0: 7/7
python tests/edge.py                                 # edge cases
python -m tests.compile_test                         # check LLM translations
```
Optional: `LLM_API_KEYS=key1,key2,key3` (keys from different Google projects) multiplies the free rate limit.

Always one worker: state lives in memory per session.
