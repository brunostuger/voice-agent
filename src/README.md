# src: the code

| File or folder | What it is |
|---|---|
| `entry.py` | Where Cloudflare starts. It's about 60 lines: it hands every request to the app in `towdemo/`, cuts off giant ones, and runs the two jobs on a timer (the sweep for calls that still need a review, and the daily clean-up). Keeping it this small means the app itself is plain Python that could run on any server. |
| `towdemo/` | The app itself. Its own README explains each file. |

When the Worker is published, Cloudflare uploads the Python files in this folder, plus the packages listed in `pylock.toml`.
