# KL, Selangor & Penang housing prices: NAPIC data → SQLite → dashboard

A standalone project in the style of the KL/Selangor weather dashboard. It shows what homes cost across **Kuala Lumpur, Selangor and Penang** using official public data, and uses only the Python standard library.

## Run it

```bash
python housing_pipeline.py            # download everything, rebuild data/housing.sqlite and dashboard.html
python housing_pipeline.py --offline  # rebuild from the files already in data/raw/
```

`dashboard.html` is a single self-contained file (data embedded as JSON; Leaflet and Chart.js load from CDNs). Open it in a browser. Options: `--db`, `--dashboard`, `--template` (default `dashboard_template.html`).

The data is quarterly (NAPIC) and monthly (open sales data), so there is no live refresh. Re-run the pipeline after NAPIC publishes a new quarter.

## Data sources (all public)

| Source | What it gives | Automated? |
|---|---|---|
| [NAPIC (JPPH) Malaysian House Price Index tables](https://napic.jpph.gov.my/en/archives/indeks-harga-rumah-malaysia), `Jadual Penerbitan MHPI Qn YYYYP.xlsx` | State average prices and indices by type (Tables I–XIV), terraced averages by district (Table VIII; Penang Island and Seberang Perai), high-rise by KL/Selangor region and Penang Island/Seberang Perai (Table X), quarterly index history from 2009 (Tables 1.0–2.3 and 4.1–4.3 for Pulau Pinang) | Yes. The pipeline finds the newest xlsx link on the listing page and parses it with a stdlib xlsx reader |
| [NAPIC Open Sales Data](https://napic.jpph.gov.my/en/open-sales-data) (Tableau Public workbook `NewPublishOpenDataMei2024`, data access enabled by the publisher) | Individual residential transfers (district, mukim, scheme, type, tenure, price, areas, month) for WP Kuala Lumpur, Selangor and Pulau Pinang (`State=Pulau%20Pinang`; Penang's numbered mukims are shown as "Mukim 12") | Yes, via the workbook's CSV export (`…/OpenTransactionData.csv?State=…&Sector=Residential`) |
| [Bank Negara Malaysia NSDP FSI07](https://data.bnm.gov.my/nsdp/residential-real-estate-prices.html) | National MHPI and annual change (cross-check) | Yes |
| [DOSM household income by state](https://data.gov.my/data-catalogue/hh_income_state) (CC BY 4.0) | Median household income → price-to-income ratio | Yes |
| [BNM Open API](https://apikijangportal.bnm.gov.my/) | SGD/MYR rate (11:30 session) and the OPR | Yes |
| `data/curated_areas.json` (**manually curated**) | Which transfers belong to which area (mukim / district / scheme-name keyword rules) and pin coordinates from OpenStreetMap Nominatim | Hand-made config, no prices. Rules can combine keys; `or` lists alternative sub-rules |
| `data/curated_foreign_buyer_rules.json` (**manually curated**) | Foreign-buyer minimum prices with source and date: federal guideline (Kementerian Ekonomi, 13 Jul 2022), PTG Selangor circular 1/2014 and the PTG Pulau Pinang guideline (updated 1 Aug 2024, section 2.2; Penang Bar circular CPC 2/25 confirms it applies from 1 Jan 2025). Each rule has `strata_min_rm` and `landed_min_rm` | Hand-made from the official documents (copies of the Selangor circular and the Penang guideline in `tools/reference/`) |

No price, psf, count or growth figure is typed in by hand: they are all computed from the files above.

## Pipeline

1. **Extract** the five sources into `data/raw/` (re-used with `--offline`, or if a download fails).
2. **Transform**: parse the NAPIC tables; map each open-data transfer to a type group (condo/flat, terraced, semi-D, detached, town/cluster, low-cost); compute psf (strata parcel area for condos/flats, main floor area for landed); assign transfers to areas with the curated rules.
3. **Aggregate** the latest 24 months of transfers per area: median, middle half (p25–p75), median psf, count, 12-month change in the median, freehold share, the share at or above the foreign-buyer minimum, and the busiest schemes. Areas need ≥30 transfers; types within an area need ≥10.
4. **Load** into `data/housing.sqlite`: `napic_series`, `transactions` (full snapshot, replaced each run), `area_stats` (one set per run), `reference` (BNM/DOSM figures) and `runs`.
5. **Present**: `dashboard.html` from `dashboard_template.html`.

## The dashboard

- Stat tiles: latest NAPIC average price and 12-month index change for KL, Selangor, Penang and Malaysia, plus the as-of quarter; price-to-income ratios and the SGD rate.
- **Prices by area** with a **Cards / Map** toggle (Leaflet + OpenStreetMap; bubbles coloured by median price, sized by transfers, with popups). Filters: state (All, KL, Selangor, Penang, KL + Selangor), level (neighbourhoods / official areas), property type, price range, search; sorting by price, psf, 12-month change, count or name. Choices are remembered in `localStorage`.
- **Price trends** (Chart.js): index since 2009 for KL vs Selangor vs Penang vs Malaysia, average prices since 2019, index by property type, a type table and NAPIC district/region averages.
- **Affordability calculator**: price, down payment (10%), rate (4.0%, an assumption), tenure (35 years) and an editable SGD rate (default BNM mid rate).
- **Recommendations & insights** computed from the data on the page, plus foreign-buyer rules for a Singapore-based buyer. For information only, not financial advice.
- **Sources & as-of dates** and caveats.

## Caveats

- NAPIC's latest quarter is **preliminary** and gets revised.
- Area figures are **medians of recorded transfers**, not a mix-adjusted index. The open data has far fewer records from late 2024 onwards, so counts show relative activity only and the 12-month change in a median mostly reflects which homes sold. Use NAPIC's index changes for trends.
- Neighbourhood rules match registered scheme or road names (for example "Mont Kiara"), so they can include or miss some homes. Sri Hartamas, Segambut and KLCC had fewer than 30 matches and are left out; KLCC is covered by "Kuala Lumpur Town Centre".
- **Penang** (added 3 Dec 2026): 5 official districts and 21 neighbourhoods were defined; 16 neighbourhoods meet the 30-transfer rule. Gelugor (23), Batu Maung (21), Balik Pulau (14), Batu Kawan (4) and Nibong Tebal (18) are left out rather than forced. Most Penang mukims are numbers in the data, so neighbourhood rules use named mukims, Mukim 10/11/12 (Bukit Relau, Teluk Kumbar, Bayan Lepas) and scheme-name keywords. Several mainland areas have too few prior-year transfers for a 12-month change.
- **Penang foreign-buyer minimums** (PTG Pulau Pinang, updated 1 Aug 2024): Island strata RM1M, landed RM3M; Seberang Perai strata RM500,000, landed RM1M (individuals); low, medium-low and medium-cost homes excluded. The federal guideline separately sets RM1M, so confirm with a lawyer.
- Pins are approximate representative points (© OpenStreetMap contributors, ODbL).
- Foreign-buyer rules change. Confirm with a lawyer or the state land office.

## Preview

`tools/shoot.py` renders screenshots into `preview/` with headless Chrome via Playwright.
