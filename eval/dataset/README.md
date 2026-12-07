# AutoReview Evaluation Dataset

Each `.json` file in this directory defines one labeled evaluation case (or a JSON array of cases) consumed by `eval/run_eval.py`.

## Schema

```json
{
  "id": "01_py_sql_injection",
  "filename": "app/db/users.py",
  "language": "python",
  "smell_type": "sql_injection",
  "patch": "@@ -10,4 +10,7 @@\n ...",
  "expected_findings": [
    {
      "line_start": 12,
      "line_end": 13,
      "category_group": "security",
      "description": "SQL query built via f-string interpolation"
    }
  ]
}
```

## Category Groups

- `security`: `security`
- `error_handling`: `error_handling`, `bug`
- `bug`: `bug`, `error_handling`
- `performance`: `performance`, `bug`
- `maintainability`: `maintainability`, `readability`, `style`

## Extending the Dataset

Drop a new `.json` file (matching the schema above) into `eval/dataset/` and run `make eval` (or `python eval/run_eval.py`). Clean cases should set `"expected_findings": []`.
