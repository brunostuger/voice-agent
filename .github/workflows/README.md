# GitHub checks

`checks.yml` tells GitHub to run three checks on its own computers every time code is pushed:

1. **Style**, with ruff: consistent formatting and common mistakes.
2. **Types**, with mypy in strict mode: every piece of data is the kind the code says it is.
3. **Tests**, with pytest.

The green "Checks" badge at the top of the main README shows the result of the latest run. Every run is listed in the Actions tab.
