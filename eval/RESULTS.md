# AutoReview Evaluation Results

- **Generated:** `2026-12-04T00:58:02+00:00`
- **Provider:** `gemini`
- **Model:** `gemini-3.5-flash-lite`
- **Min severity:** `minor`
- **Line tolerance:** `±2` lines
- **Dataset size:** 30 cases (8 clean)

## Aggregate Metrics

| Metric | Value |
| --- | --- |
| Recall (`detected / expected`) | 19/22 (86.4%) |
| Precision (`matched / all`) | 19/25 (76.0%) |
| False positives on clean cases | 0 finding(s) across 0/8 clean case(s) |
| Average latency | 5349.4 ms |

## Per-Category Recall

| Category Group | Detected | Expected | Recall |
| --- | ---: | ---: | ---: |
| `security` | 5 | 5 | 100.0% |
| `error_handling` | 4 | 4 | 100.0% |
| `bug` | 4 | 4 | 100.0% |
| `performance` | 3 | 4 | 75.0% |
| `maintainability` | 3 | 5 | 60.0% |

## Per-Case Results

| Case ID | Language | Smell Type | Expected | Detected | Findings | Latency (ms) | Outcome | Details |
| --- | --- | --- | ---: | ---: | ---: | ---: | --- | --- |
| `01_py_sql_injection` | `python` | `sql_injection` | 1 | 1 | 1 | 3389.2 | DETECTED | L9 [security/critical] SQL Injection Vulnerability |
| `02_py_hardcoded_secret` | `python` | `hardcoded_secret` | 1 | 1 | 1 | 6034.5 | DETECTED | L3 [security/critical] Hardcoded Secret Key |
| `03_py_bare_except` | `python` | `bare_except` | 1 | 1 | 1 | 3779.1 | DETECTED | L15 [error_handling/critical] Bare except clause |
| `04_py_swallowed_exception` | `python` | `swallowed_exception` | 1 | 1 | 1 | 9964.6 | DETECTED | L23 [error_handling/major] Silent exception swallowing |
| `05_py_mutable_default` | `python` | `mutable_default_arg` | 1 | 1 | 1 | 6132.7 | DETECTED | L4 [bug/major] Mutable default argument used in function definition |
| `06_py_n_plus_one` | `python` | `n_plus_one_query` | 1 | 1 | 2 | 5555.8 | DETECTED | L20 [performance/major] N+1 query problem; L20 [error_handling/major] Unhandled NoResultFound exception |
| `07_py_god_function` | `python` | `god_function` | 1 | 0 | 1 | 5397.9 | MISSED | L24 [bug/critical] Lack of database transaction and rollback on payment failure |
| `08_py_deep_nesting` | `python` | `deep_nesting` | 1 | 1 | 1 | 7381.7 | DETECTED | L6 [maintainability/minor] Deep nesting code smell |
| `09_py_magic_numbers` | `python` | `magic_numbers` | 1 | 0 | 0 | 3258.3 | MISSED | No findings returned |
| `10_py_duplicated_code` | `python` | `duplicated_code` | 1 | 1 | 2 | 9219.4 | DETECTED | L6 [maintainability/minor] Duplicated CSV row construction logic; L15 [maintainability/minor] Duplicated CSV row construction logic |
| `11_py_missing_input_validation` | `python` | `missing_input_validation` | 1 | 1 | 2 | 8038.8 | DETECTED | L10 [bug/major] Use of float for monetary values; L11 [bug/major] Missing sufficient funds validation |
| `12_py_resource_leak` | `python` | `resource_leak` | 1 | 1 | 1 | 2939.5 | DETECTED | L5 [error_handling/major] Unclosed file handle |
| `13_py_unused_variable` | `python` | `unused_variable` | 1 | 1 | 1 | 6660.0 | DETECTED | L8 [maintainability/minor] Unused local variable |
| `14_py_blocking_in_async` | `python` | `blocking_in_async` | 1 | 1 | 2 | 7782.2 | DETECTED | L7 [performance/major] Blocking synchronous sleep in async function; L8 [performance/major] Blocking synchronous HTTP request in async function |
| `15_py_sql_injection_format` | `python` | `sql_injection` | 1 | 1 | 1 | 5271.7 | DETECTED | L11 [security/critical] SQL Injection Vulnerability |
| `16_py_resource_leak_conn` | `python` | `resource_leak` | 1 | 1 | 1 | 6304.0 | DETECTED | L6 [error_handling/major] Unclosed database connection |
| `17_py_swallowed_exception_http` | `python` | `swallowed_exception` | 1 | 1 | 1 | 1473.1 | DETECTED | L20 [bug/major] Incorrect return value on error |
| `18_py_blocking_subprocess_async` | `python` | `blocking_in_async` | 1 | 0 | 1 | 1561.6 | MISSED | L9 [security/major] Use of shell=False with unvalidated input or proper async handling |
| `19_js_sql_injection` | `javascript` | `sql_injection` | 1 | 1 | 1 | 1678.5 | DETECTED | L11 [security/critical] SQL Injection Vulnerability |
| `20_js_hardcoded_secret` | `javascript` | `hardcoded_secret` | 1 | 1 | 1 | 7121.2 | DETECTED | L3 [security/critical] Hardcoded JWT Secret |
| `21_js_swallowed_exception` | `javascript` | `swallowed_exception` | 1 | 1 | 1 | 2022.1 | DETECTED | L16 [error_handling/minor] Silently ignored webhook delivery failure |
| `22_js_n_plus_one` | `javascript` | `n_plus_one_query` | 1 | 1 | 1 | 1344.7 | DETECTED | L9 [performance/major] N+1 query problem |
| `23_clean_py_parameterized_sql` | `python` | `clean` | 0 | 0 | 0 | 6456.2 | PASS | No false positives |
| `24_clean_py_env_secret` | `python` | `clean` | 0 | 0 | 0 | 6797.3 | PASS | No false positives |
| `25_clean_py_context_manager` | `python` | `clean` | 0 | 0 | 0 | 5146.8 | PASS | No false positives |
| `26_clean_py_async_httpx` | `python` | `clean` | 0 | 0 | 0 | 5796.5 | PASS | No false positives |
| `27_clean_py_early_returns` | `python` | `clean` | 0 | 0 | 0 | 7145.6 | PASS | No false positives |
| `28_clean_py_none_default` | `python` | `clean` | 0 | 0 | 0 | 6366.2 | PASS | No false positives |
| `29_clean_js_parameterized_query` | `javascript` | `clean` | 0 | 0 | 0 | 7394.7 | PASS | No false positives |
| `30_clean_js_validation` | `javascript` | `clean` | 0 | 0 | 0 | 3066.7 | PASS | No false positives |
