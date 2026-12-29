# Restructure suggestion: one schema with an `island` column

*2026-12-23*

## Goal

Stop uploading the same kinds of data into separate schemas for each island (`oahu.*`, `big_island.*`). Instead, keep one set of tables in which every row says which island it belongs to. Combine the island-specific scripts so that each step is written once, while still running **each step as its own script**, so an error points to one script, one island and one file.

## Where things stand

| Dataset | Oahu table | Big Island table | Scripts |
|---|---|---|---|
| Production (hourly MWh) | `oahu.production_mwh` | `big_island.production_mwh` | a reshape script and an upload script for each island. The two reshape scripts are nearly identical. |
| ECRC fuel oil (FOAC) | `oahu.fuel_oil` | – | 1.1 / 1.2 |
| ECRC generation costs | `oahu.generation_cost_components` | – | 2.1 / 2.2 |
| ECRC heat rate | `oahu.heat_rate` | – | 3.1 / 3.2 |
| ECRC purchased energy | `oahu.purchased_energy`, `oahu.erc_list` | – | 4.1 / 4.2 |
| ECRC purchased cost components | `oahu.purchased_cost_components` | – | 4.3 / 4.4 |
| ECRC purchased composite | `oahu.purchased_composite` | – | 4.5 / 4.6 |
| ECRC residential bill | `oahu.res_bill_detail` | – | 5.1 / 5.2 |

Problems with the current setup:

- **The upload scripts behave differently from one another.** The Big Island production upload skips rows already in the table. The Oahu one inserts every row in the CSV, so a leftover CSV uploads its months a second time. As of 2026-12-23, both production uploads also delete their CSV after a successful upload, but that only works around the problem.
- **The same code is copied into every script**, with small differences: running psql, moving files to the archive and deleting CSVs. A fix made in one copy doesn't reach the others.
- **The database doesn't stop duplicates itself.** Nothing in the tables rejects the same month being loaded twice.
- **Each new island means another schema** and another full set of scripts.

`rps_annual_reports` and `heco_installed_solar` aren't split by island and are out of scope here.

---

## Database design

### 1. An island lookup table

```sql
CREATE TABLE island (
    island   text PRIMARY KEY,   -- 'oahu', 'big_island', 'maui', 'molokai', 'lanai'
    utility  text NOT NULL       -- 'HECO', 'HELCO', 'MECO'
);
```

Every data table's `island` column refers to this table, so a typo like `'Oahu'` or `'big island'` is rejected when you load, instead of becoming a separate island.

### 2. `island` in every table and every unique key

Example for production:

```sql
CREATE TABLE production_mwh (
    island      text NOT NULL REFERENCES island,
    datetime    timestamp NOT NULL,
    plant_name  text NOT NULL,
    mwh         double precision,
    source_file text,
    loaded_at   timestamptz NOT NULL DEFAULT now(),
    UNIQUE (island, datetime, plant_name)
);
```

Suggested unique keys:

| Table | Unique on |
|---|---|
| production_mwh | island, datetime, plant_name |
| erc_list | island, erc_name (primary key) |
| purchased_energy | island, erc_name, date |
| other ECRC tables | island + their current natural key (usually date + line or component) |

With these keys, the uploads can use `INSERT ... ON CONFLICT DO NOTHING` to skip rows that are already loaded. If a corrected filing should replace old values, they can use `ON CONFLICT ... DO UPDATE` instead. Either way, **the database itself prevents duplicates**, whether or not an old CSV was left behind.

### 3. `erc_list` keyed by island

The same name, such as "FIT" or "As Available I", could appear on more than one island and refer to a different contract on each. So:

```sql
CREATE TABLE erc_list (
    island                        text NOT NULL REFERENCES island,
    erc_name                      text NOT NULL,
    "fossil/renewable"            text,
    price_included_in_erc_filing  text,
    erc_group                     text,
    PRIMARY KEY (island, erc_name)
);

-- in purchased_energy:
FOREIGN KEY (island, erc_name) REFERENCES erc_list (island, erc_name)
```

The upload still has to add new plants to `erc_list` before loading `purchased_energy`, just as 4.2 does now.

### 4. Columns for tracing problems: `source_file` and `loaded_at`

Add both to every data table. When a month looks wrong:

```sql
SELECT DISTINCT source_file, loaded_at
FROM purchased_energy
WHERE island = 'oahu' AND date = '2026-12-01';
```

To fix it, delete the rows from that file and reload them:

```sql
DELETE FROM purchased_energy
WHERE source_file = 'oahu_ecrc_2026_12_purchased_component.pdf';
```

### 5. Schema name

Put the shared tables in one schema, for example `heco_data`, which would cover HECO, HELCO and MECO. The name still needs to be decided.

---

## Script design

### 6. One script per step, with a required `--island` option

```
python 4.1_get_ecrc_purchased_data.py   --island oahu
python 4.2_upload_purchased_energy.py   --island oahu
python reshape_production.py            --island big_island
python upload_production.py             --island big_island
```

- The option is **required and has no default**, so a script can never run for the wrong island without you choosing it.
- Steps are still run one at a time, as they are now.
- Every message and error starts with the island and the file name, for example `[oahu] oahu_ecrc_2026_04_purchased_component.pdf: ...`.

### 7. A shared module for common code

```
scripts/
  common/
    islands.py      # island list, utility code, folder paths for each island, file-name patterns
    db.py           # run psql (ON_ERROR_STOP, one transaction), ON CONFLICT uploads
    files.py        # archive raw files, delete a CSV after a successful upload
  ecrc/
    1.1_get_ecrc_foac_data.py
    1.2_upload_ecrc_foac.py
    ...
  production_data/
    reshape_production.py
    upload_production.py
```

Archiving, CSV deletion and duplicate handling are written once, so every island and dataset works the same way.

### 8. Island-specific reading kept in separate functions

HELCO and MECO filings probably don't match HECO's layout or line numbers. Keep a separate reading function for each island where the layouts differ, and have the script choose one by island:

```python
PARSERS = {
    "oahu": parse_heco_purchased,
    "big_island": parse_helco_purchased,
}
rows = PARSERS[args.island](pdf_path)
```

This avoids `if island == ...` checks scattered through the code, and when a reading step fails, the traceback names that island's function.

Where possible, read names and values from the document itself rather than matching fixed line numbers. Script 4.1 now does this, because the December 2026 filing renumbered its lines.

### 9. Island column in each CSV, checked on upload

Each "get" or "reshape" script writes `island` (and `source_file`) as columns in its CSV. Before loading, the upload script checks that **every row's island matches `--island`** and stops if one doesn't. That catches a file from the wrong folder before anything reaches the database.

### 10. Data folders stay split by island

Keep the input files and outputs where they are (`oahu/ecrc/...`, `big_island/production_data/...`). Only the scripts move into the shared `scripts/` folder. `common/islands.py` maps each island to its folders.

---

## Migration plan

Work on one dataset at a time. Old and new can run side by side until each dataset is checked.

### Phase 1 – Pilot with production data

Production is the best place to start: the two islands' scripts are already nearly the same, the table is simple, and both islands have data.

1. Create the `island` lookup table and the new `production_mwh` table, with `island`, the unique key, `source_file` and `loaded_at`.
2. Copy the existing data:
   ```sql
   INSERT INTO heco_data.production_mwh (island, datetime, plant_name, mwh)
   SELECT 'oahu', datetime, plant_name, mwh FROM oahu.production_mwh;

   INSERT INTO heco_data.production_mwh (island, datetime, plant_name, mwh)
   SELECT 'big_island', datetime, plant_name, mwh FROM big_island.production_mwh;
   ```
   If this fails on the unique key, the old tables already contain duplicates. Clean those up first.
3. Check the row counts and date ranges for each island against the old tables.
4. Replace each old table with a view of the same name, so existing queries and reports keep working:
   ```sql
   ALTER TABLE oahu.production_mwh RENAME TO production_mwh_old;
   CREATE VIEW oahu.production_mwh AS
       SELECT datetime, plant_name, mwh
       FROM heco_data.production_mwh WHERE island = 'oahu';
   ```
5. Write `common/` and the combined `reshape_production.py` and `upload_production.py`.
6. Run the new scripts on the next month's files for both islands. Compare the results with what the old scripts produce.
7. Once you're confident, archive the old production scripts and drop the `*_old` tables.

### Phase 2 – ECRC tables

Repeat Phase 1 for each ECRC table, in the order the scripts run (1.x through 5.x). Do `erc_list` before `purchased_energy` because of the foreign key.

### Phase 3 – New islands

Adding an island then means:
1. One row in `island`.
2. One folder entry in `common/islands.py`.
3. A new reading function, only where that island's filings use a different layout.

No new schema and no new set of scripts.

### Phase 4 – Clean up

- Remove the views of the old schemas once all queries and reports use the shared tables.
- Update `README.md` and `FILE_STRUCTURE.md`.

---

## Decisions still needed

1. **Which islands will be added?** Maui, Molokai, Lanai? This decides how much to invest in separate reading functions for each island.
2. **Do the HELCO and MECO ECRC filings have the same fields as HECO's?** If not, each shared table needs every field any island reports, with blanks allowed where an island doesn't have one. In some cases a separate table may be cleaner.
3. **Corrections: should a re-upload skip existing rows or replace them?** This decides between `ON CONFLICT DO NOTHING` and `ON CONFLICT ... DO UPDATE`.
4. **Schema name** for the shared tables.
5. **What uses the current tables?** Queries, dashboards and colleagues' code. That decides how long the old-name views need to stay.
