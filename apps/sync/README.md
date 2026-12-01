# relay-sync: the folder helper

Keeps one folder on your computer in step with one Relay project, so nobody emails files.

```powershell
# On the project page: Connections -> create a token with "Allow writes". Then:
$env:RELAY_TOKEN = "rly_a_..."
uv run relay-sync init "C:\Users\me\Relay\Sphere" --server https://<relay-host> --project <project id>
uv run relay-sync watch "C:\Users\me\Relay\Sphere"
```

| Command | What it does |
|---|---|
| `watch FOLDER` | Syncs every 10 seconds until you stop it |
| `sync FOLDER` | One pass |
| `edit FOLDER Model.xlsx` | Tells your collaborator you're editing it |
| `done FOLDER Model.xlsx` | Releases it (uploading a new version also releases it) |
| `status FOLDER` | Shows each file's version and whether you're in sync |

## How it behaves

- **You save a file:** it uploads as the next version. You see the change check's summary, for example "2 cell changes; 5 places in documents still quote old numbers".
- **Your collaborator uploads:** the new version downloads into your folder. If the file is open in Excel, PowerPoint or Word, it waits and tells you to close it first.
- **You both changed the same file:** nothing is overwritten. Your file stays as it is, and theirs is saved next to it as `Model (conflict v3 from Bob).xlsx`. Merge what you need into your file, then delete the conflict copy, and your file uploads as the next version.
- **Every version stays in Relay,** so nothing is lost even after a conflict.
- **What it ignores:** hidden files, Office lock files (`~$...`), temp files, and files modified in the last 2 seconds (still being saved).

## Limits (milestone 1)

- Only top-level files are synced, not subfolders.
- Deleting a file locally doesn't delete it in Relay; it downloads again on the next pass.
- If you pass `--token` to `init`, the token is saved in `FOLDER/.relay/config.json`. Prefer the `RELAY_TOKEN` environment variable.
