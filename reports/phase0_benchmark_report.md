# Phase 0 Gemini Flash Prompt Benchmark Report

- **Model:** `gemini-3.5-flash-lite` (thinking: `minimal`)
- **Completed / Total:** 24 / 24
- **Failure Rate:** 0.0%
- **Latency (p50 / p95):** 2798 ms / 3792 ms
- **Estimated Total Cost:** USD 0.002973 (avg USD 0.000124/prompt)
- **Coding 4-Section Compliance:** 12 / 12
- **Short-Prompt Conciseness Pass:** 2 / 3

| ID | Mode | Category | In Chars | Out Chars | Bloat | Latency (ms) | In/Out Tok | Est. Cost (USD) | Coding Struct | Status |
| --- | --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | --- | --- |
| gen-01 | general | short_simple | 64 | 139 | 2.17x | 3081 | 129/29 | 0.000037 | n/a | ok |
| gen-02 | general | short_simple | 59 | 101 | 1.71x | 2651 | 128/20 | 0.000031 | n/a | ok |
| gen-03 | general | short_simple | 34 | 299 | 8.79x | 3487 | 124/64 | 0.000057 | n/a | ok |
| gen-04 | general | summarization | 126 | 281 | 2.23x | 1958 | 140/66 | 0.000061 | n/a | ok |
| gen-05 | general | comparison | 129 | 663 | 5.14x | 2408 | 142/137 | 0.000103 | n/a | ok |
| gen-06 | general | brainstorming | 154 | 570 | 3.70x | 2894 | 148/118 | 0.000093 | n/a | ok |
| gen-07 | general | rewriting | 164 | 172 | 1.05x | 3115 | 148/32 | 0.000041 | n/a | ok |
| gen-08 | general | planning | 145 | 486 | 3.35x | 1171 | 146/107 | 0.000086 | n/a | ok |
| gen-09 | general | decision_analysis | 163 | 408 | 2.50x | 1068 | 151/98 | 0.000081 | n/a | ok |
| gen-10 | general | documentation | 179 | 322 | 1.80x | 3018 | 153/62 | 0.000060 | n/a | ok |
| gen-11 | general | research | 144 | 346 | 2.40x | 1183 | 138/57 | 0.000055 | n/a | ok |
| gen-12 | general | feedback | 148 | 562 | 3.80x | 1220 | 144/116 | 0.000091 | n/a | ok |
| code-01 | coding | bug_fix | 133 | 899 | 6.76x | 3276 | 141/177 | 0.000127 | PASS | ok |
| code-02 | coding | refactoring | 151 | 1196 | 7.92x | 4003 | 145/217 | 0.000152 | PASS | ok |
| code-03 | coding | frontend | 149 | 1114 | 7.48x | 3483 | 147/235 | 0.000163 | PASS | ok |
| code-04 | coding | database | 156 | 1066 | 6.83x | 1657 | 150/245 | 0.000170 | PASS | ok |
| code-05 | coding | windows_systems | 160 | 1607 | 10.04x | 3068 | 151/335 | 0.000224 | PASS | ok |
| code-06 | coding | testing | 154 | 1129 | 7.33x | 3044 | 142/223 | 0.000155 | PASS | ok |
| code-07 | coding | api_design | 137 | 1704 | 12.44x | 2702 | 143/343 | 0.000227 | PASS | ok |
| code-08 | coding | cli_tool | 174 | 1578 | 9.07x | 1958 | 148/360 | 0.000238 | PASS | ok |
| code-09 | coding | performance | 132 | 936 | 7.09x | 1322 | 155/204 | 0.000146 | PASS | ok |
| code-10 | coding | ci_cd | 134 | 1375 | 10.26x | 3792 | 140/259 | 0.000176 | PASS | ok |
| code-11 | coding | security | 132 | 1608 | 12.18x | 3727 | 148/333 | 0.000222 | PASS | ok |
| code-12 | coding | short_simple | 77 | 1239 | 16.09x | 1552 | 134/259 | 0.000176 | PASS | ok |
