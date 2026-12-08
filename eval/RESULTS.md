# AutoReview Evaluation Results

- **Generated:** `2026-12-08T13:52:29+00:00`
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
| Average latency | 6373.4 ms |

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
| `01_py_sql_injection` | `python` | `sql_injection` | 1 | 1 | 1 | 1728.0 | DETECTED | L9 [security/critical] SQL Injection Vulnerability |
| `02_py_hardcoded_secret` | `python` | `hardcoded_secret` | 1 | 1 | 1 | 8433.7 | DETECTED | L3 [security/critical] Hardcoded API Key |
| `03_py_bare_except` | `python` | `bare_except` | 1 | 1 | 1 | 8500.4 | DETECTED | L15 [error_handling/critical] Bare except clause catches all exceptions |
| `04_py_swallowed_exception` | `python` | `swallowed_exception` | 1 | 1 | 1 | 6141.8 | DETECTED | L23 [error_handling/major] Silent exception swallowing |
| `05_py_mutable_default` | `python` | `mutable_default_arg` | 1 | 1 | 1 | 8703.1 | DETECTED | L4 [bug/major] Mutable default argument in function signature |
| `06_py_n_plus_one` | `python` | `n_plus_one_query` | 1 | 1 | 2 | 1843.4 | DETECTED | L20 [error_handling/major] Use of scalar_one() can raise NoResultFound; L18 [performance/minor] N+1 query problem |
| `07_py_god_function` | `python` | `god_function` | 1 | 0 | 2 | 6160.3 | MISSED | L20 [bug/major] Inventory check and payment processing lack transaction rollback; L10 [bug/minor] Floating-point arithmetic for currency calculation |
| `08_py_deep_nesting` | `python` | `deep_nesting` | 1 | 1 | 1 | 10328.1 | DETECTED | L6 [readability/minor] Deeply nested conditional statements |
| `09_py_magic_numbers` | `python` | `magic_numbers` | 1 | 0 | 0 | 916.4 | MISSED | No findings returned |
| `10_py_duplicated_code` | `python` | `duplicated_code` | 1 | 1 | 1 | 5637.9 | DETECTED | L6 [maintainability/minor] Duplicate CSV row building logic |
| `11_py_missing_input_validation` | `python` | `missing_input_validation` | 1 | 1 | 2 | 15357.1 | DETECTED | L11 [bug/critical] Missing sufficient funds check; L10 [bug/major] Use of float for monetary amounts |
| `12_py_resource_leak` | `python` | `resource_leak` | 1 | 1 | 1 | 1435.0 | DETECTED | L5 [error_handling/major] Unclosed file handle |
| `13_py_unused_variable` | `python` | `unused_variable` | 1 | 1 | 1 | 6349.1 | DETECTED | L8 [maintainability/minor] Unused local variable |
| `14_py_blocking_in_async` | `python` | `blocking_in_async` | 1 | 1 | 2 | 7998.1 | DETECTED | L7 [performance/major] Blocking time.sleep in async function; L8 [performance/major] Blocking synchronous HTTP request in async function |
| `15_py_sql_injection_format` | `python` | `sql_injection` | 1 | 1 | 1 | 6423.8 | DETECTED | L11 [security/critical] SQL Injection Vulnerability |
| `16_py_resource_leak_conn` | `python` | `resource_leak` | 1 | 1 | 1 | 1550.7 | DETECTED | L8 [error_handling/major] Database connection is not closed |
| `17_py_swallowed_exception_http` | `python` | `swallowed_exception` | 1 | 1 | 1 | 29388.8 | DETECTED | L19 [bug/major] HTTP errors return True instead of False |
| `18_py_blocking_subprocess_async` | `python` | `blocking_in_async` | 1 | 0 | 1 | 8296.0 | MISSED | L9 [security/major] Use of shell=False with unvalidated string arguments in subprocess.run |
| `19_js_sql_injection` | `javascript` | `sql_injection` | 1 | 1 | 1 | 2046.4 | DETECTED | L11 [security/critical] SQL Injection Vulnerability |
| `20_js_hardcoded_secret` | `javascript` | `hardcoded_secret` | 1 | 1 | 1 | 5222.7 | DETECTED | L3 [security/critical] Hardcoded JWT Secret |
| `21_js_swallowed_exception` | `javascript` | `swallowed_exception` | 1 | 1 | 1 | 1649.1 | DETECTED | L16 [error_handling/minor] Silent catch block ignores errors |
| `22_js_n_plus_one` | `javascript` | `n_plus_one_query` | 1 | 1 | 1 | 5927.1 | DETECTED | L9 [performance/major] N+1 query problem in loop |
| `23_clean_py_parameterized_sql` | `python` | `clean` | 0 | 0 | 0 | 1433.5 | PASS | No false positives |
| `24_clean_py_env_secret` | `python` | `clean` | 0 | 0 | 0 | 6809.5 | PASS | No false positives |
| `25_clean_py_context_manager` | `python` | `clean` | 0 | 0 | 0 | 7625.4 | PASS | No false positives |
| `26_clean_py_async_httpx` | `python` | `clean` | 0 | 0 | 0 | 6353.0 | PASS | No false positives |
| `27_clean_py_early_returns` | `python` | `clean` | 0 | 0 | 0 | 7067.0 | PASS | No false positives |
| `28_clean_py_none_default` | `python` | `clean` | 0 | 0 | 0 | 5320.8 | PASS | No false positives |
| `29_clean_js_parameterized_query` | `javascript` | `clean` | 0 | 0 | 0 | 1231.4 | PASS | No false positives |
| `30_clean_js_validation` | `javascript` | `clean` | 0 | 0 | 0 | 5324.6 | PASS | No false positives |
