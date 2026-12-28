# Monster-tilbud

Finds the cheapest Monster energy drinks in Vestfold, Norway, and shows them on a dashboard:
https://claude.ai/artifact/8GPPip2okpTNoUW7ErEAwc
(slug `3ad5ed33-a963-434c-ba01-1f5851e280db`, title `Monster Deals Vestfold`)

Reply in the language the user writes in (Norwegian or English).

## Updating the dashboard

When the user says "kjør opp", "oppdater", "sjekk i dag", "run it" or similar, do all of this:

1. **Scan:** `python3 monster.py` (on Windows: `py monster.py`). Standard library only, nothing to install.
   If it exits with an error, stop and say what failed. Never upload an incomplete scan.
2. **Check:** `python3 check.py`. Look for:
   - flavors that are not real flavors, such as text from a flyer heading
   - multipacks priced as one can (`per_can` should normally be about 10 to 50 kr)
   - things that are not the drink, such as toys

   Fix the cause in `monster.py` and scan again.
3. **Upload** with the claude-artifacts tools (load them with ToolSearch if they are deferred):
   - `get_artifact`: note `read` (who it is shared with).
   - `db_list` on collection `datasets`: note the version of `prices` and `scan`.
   - `upload_asset`: `report/dashboard/monster-prices.json` and `report/dashboard/monster-scan.json`.
   - `db_write`, both in one call, op `update` with `ifVersion`:
     - `datasets/prices` and `datasets/scan`
     - `source`: `{"kind": "file", "name": "<file name>", "url": "<url from upload_asset>"}`
     - `updated`: `{"at": "<scanned_at from monster-scan.json>", "by": "Monster scanner"}`
   - If `read` is not `owner`, pass it as `shared_live` in both writing calls. `upload_asset` also takes `artifact_title`.
4. **Report:** deals first, then the cheapest Ultra White and Ultra Ruby Red. Give the price per can, and when flyer offers end.

An update changes no files in git, so don't commit or open a pull request for one.
Don't change the dashboard page itself unless asked.

## Rules

- Every flyer offer is a deal. A chain price is a deal when it is at most 92 % of its usual price.
- Price age comes from Kassalapp's `price_history`, never from `updated_at`: that one changes without a new price.
- Prices older than 7 days are excluded, and shown as excluded under Data sources.
- The Kassalapp key comes from `.env` on a PC, and from a network secret in the cloud. Never print it, commit it or ask for it in chat.

## Running in the cloud

The cloud environment needs:

- a **network secret** for the website `kassal.app`, type Bearer (header `Authorization`, prefix `Bearer`)
- `squid-api.tjek.com` under allowed domains

The scanner then runs without a key of its own: the proxy adds it to the requests. `KASSAL_API_KEY` is not set there, and that is fine.
