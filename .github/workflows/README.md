# GitHub checks

`checks.yml` tells GitHub to run four checks on its own computers every time code is pushed:

1. **Style**, with ruff: consistent formatting and common mistakes.
2. **Types**, with mypy in strict mode: every piece of data is the kind the code says it is.
3. **Tests**, with pytest.
4. **Demo page tests**, with Node's own test runner: the page's logic, its list of places and when it asks for the board (`web/logic.js`, `web/places.js`, `web/watcher.js`).

The three tools it borrows (to download the code, install uv and install Node) are named by their exact commit, so none of them can change without a change in this file.

The green "Checks" badge at the top of the main README shows the result of the latest run. Every run is listed in the Actions tab.
