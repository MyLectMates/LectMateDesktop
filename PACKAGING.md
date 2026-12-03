# Packaging LectMate Desktop

LectMate ships as a single windowed Windows executable built with PyInstaller.
The build is defined by [`LectMate.spec`](LectMate.spec) and driven by
[`build.ps1`](build.ps1); both must run from the repository root (the script
also changes to its own directory, so invoking it by absolute path is fine).

## Prerequisites

- Windows 10/11 x64.
- Python 3.12 x64 in the repository-local `.venv`.
- Build tools installed into that venv:

```powershell
cd D:/AWS/LectMate/LectMateDesktop
py -3.12 -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements.txt -r requirements-build.txt
```

`pyinstaller` and `pillow` are build-only dependencies (`requirements-build.txt`).
Pillow is needed only to regenerate the icon; PyInstaller can embed the checked-in
`.ico` without it. `mutagen` is a runtime dependency and is bundled because file
duration probing uses it instead of a blocking `ffprobe` subprocess.

## Build

```powershell
cd D:/AWS/LectMate/LectMateDesktop
.\build.ps1
```

If local execution policy blocks the script:

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\build.ps1
```

The script uses `<repo>\.venv\Scripts\python.exe` explicitly and runs:

```powershell
.venv\Scripts\python.exe -m PyInstaller --clean --noconfirm LectMate.spec
```

`--clean` clears PyInstaller's cache; `--noconfirm` replaces the previous
`dist\LectMate.exe` and `build\LectMate\` contents. On success the script prints
the absolute executable path and size:

```text
Built: D:\AWS\LectMate\LectMateDesktop\dist\LectMate.exe
Size:  ... MB
```

Equivalent manual invocation from the repo root:

```powershell
.venv\Scripts\python.exe -m PyInstaller --clean --noconfirm LectMate.spec
```

## Releases

`.github/workflows/release.yml` builds and publishes the Windows x64 release on
GitHub. It runs on a `v*` tag push or manually from the Actions tab
(`workflow_dispatch`, input `version`, default `1.0.1`). The workflow:

1. runs the full pytest suite;
2. verifies the release version is `MAJOR.MINOR.PATCH` and matches
   `[project].version` in `pyproject.toml`;
3. builds `dist\LectMate.exe` with PyInstaller;
4. runs the packaged `--smoke` check (which also fails if the bundled soundcard
   backend cannot import);
5. publishes `LectMate-<version>-windows-x64.exe`, `LICENSE.txt` and
   `SHA256SUMS.txt` as a GitHub Release with generated notes. Re-running the
   workflow re-uploads the assets with `--clobber`.

Publish a new version by bumping `pyproject.toml` and pushing a matching tag:

```powershell
git tag v1.0.1
git push origin v1.0.1
```

Tags whose name does not match `pyproject.toml` fail the version gate.

## One-file behavior

`LectMate.spec` passes `a.binaries`, `a.datas` and the PYZ archive directly to
`EXE` and never creates a `COLLECT` tree, so the result is one file:
`dist\LectMate.exe`. The spec sets `console=False`, so it runs as a windowed GUI
app with no console window, and `upx=False` (UPX-compressed Qt DLLs are fragile
and trigger antivirus false positives).

At every launch the PyInstaller bootloader unpacks the interpreter, PySide6/Qt
plugins, NumPy, soundcard's cffi backend, websockets, requests, certifi's CA
bundle, the Qt theme and the icon into a temporary `_MEIxxxxxx` directory, then
starts `main.py`. That directory is removed when the process exits. This means:

- **No Python installation is required** on the target machine, and no
  `PYTHONPATH`/site-packages setup is needed.
- First window paint can take a few seconds because of the one-file extraction;
  one-dir builds start faster but produce a directory instead of a single file.
- The executable is x64 Windows only. It is not signed; SmartScreen may warn.
- User state is still written outside the bundle: configuration to
  `%APPDATA%\LectMateDesktop\config.json` and live sessions to
  `Documents\LectMateDesktop\sessions\<timestamp>\`. These paths are unaffected
  by one-file extraction.

## Bundled data paths

`lectmate/resources.py` resolves resources through `bundle_dir()`:
`Path(sys._MEIPASS)` when frozen, otherwise the repository root (the parent of
the `lectmate` package). Paths inside the one-file archive therefore mirror the
source tree:

| Source | Bundle destination | Reader |
|---|---|---|
| `lectmate/ui/theme.qss` | `lectmate/ui/theme.qss` | `lectmate/app.py:load_stylesheet()` |
| `assets/lectmate.ico` | `assets/lectmate.ico` | `lectmate/resources.py:application_icon()` |

`lectmate.resources.application_icon()` lazily imports PySide6 and returns a
`QIcon` built from that ICO; importing `lectmate.resources` has no filesystem
or Qt side effects. Keep new read-only files in the spec's `datas` list at the
same relative destination if runtime code resolves them via `resource_path()`.

Runtime packages use `collect_data_files()` for `certifi`, `requests`, `websockets` and
`soundcard`, explicit `hiddenimports` for the websockets asyncio/sync APIs and the
`soundcard`/`cffi`/`_cffi_backend` backend, and `collect_submodules()` for Mutagen's
format handlers; `PySide6.QtMultimedia` (history playback) is a hidden import. `soundcard`
also ships its own PyInstaller hook through its `pyinstaller40` entry point; collecting its
data explicitly in the spec keeps `mediafoundation.py.h` in the bundle even if that hook
disappears. The PySide6/QtMultimedia hook pulls the Windows media backend/plugins.
`tests`, `scripts`, `pytest`, and `_pytest` are excluded from the analysis.

## Icon regeneration

The checked-in icon is generated from `assets/make_icon.py` (Pillow). The
script renders a 1024 px supersampled master, writes `assets/lectmate_1024.png`,
writes the 512 px `assets/lectmate.png`, and assembles
`assets/lectmate.ico` from independently rendered frames at 16, 24, 32, 48, 64,
128 and 256 px. The 16/24 px frames use three thick bars instead of five so the
mark stays readable in the taskbar and Explorer.

```powershell
cd D:/AWS/LectMate/LectMateDesktop
.venv\Scripts\python.exe assets\make_icon.py
```

Re-run the build after changing the icon so the executable embeds the new
frames. The design uses a dark rounded-square tile, amber waveform bars, a teal
centre bar, and no text.

## Smoke test

`main.py` supports hidden smoke flags used by packaging checks:

```powershell
.\dist\LectMate.exe --smoke                 # offscreen build/window/exit, exit code 0
.\dist\LectMate.exe --smoke --lang zh_CN     # same, Simplified Chinese UI
```

PowerShell one-file check (the bootloader parent may not expose the window):

```powershell
$p = Start-Process -FilePath .\dist\LectMate.exe -ArgumentList '--smoke' -PassThru
if (-not $p.WaitForExit(180000)) { $p.Kill(); throw 'smoke test timed out' }
"exit=$($p.ExitCode)"

$p = Start-Process -FilePath .\dist\LectMate.exe -ArgumentList '--lang zh_CN' -PassThru
Start-Sleep -Seconds 12
Get-Process LectMate | ForEach-Object { $_.Refresh(); "pid=$($_.Id) title=[$($_.MainWindowTitle)]" }
Get-Process LectMate | Stop-Process -Force
```

For a visual check, confirm the dark amber/teal theme, the six pages, the app
icon in the title bar/taskbar, and that Settings shows both "Open config folder"
and "Open sessions folder". The executable is windowed, so startup errors appear
in a PyInstaller error dialog rather than stdout.

## Expected size caveat

A one-file PySide6 build is large: Qt6 DLLs, Qt platform plugins, NumPy and the
Python runtime dominate the payload. This checkout built to about 79 MiB (82.8 MB) with
PySide6 6.12.0 (including QtMultimedia), NumPy 2.x and Python 3.12.8; expect a roughly 60–100 MB
executable depending on tool versions and bundled Qt translations. The one-file
bootloader also compresses the archive, trading file size for launch time. UPX
is intentionally disabled, so sizes are larger than UPX-packed builds.

## Troubleshooting

- `PyInstaller is not installed in .venv`: install the build dependencies shown
  above.
- A missing-module dialog at launch: add the module's package to `hiddenimports`
  or `collect_all()` in `LectMate.spec`, then rebuild with `--clean`.
- `soundcard` fails to load its WASAPI/cffi backend: verify `soundcard`, `cffi` and
  `_cffi_backend` remain in the spec's `hiddenimports`, and do not exclude `soundcard`'s
  PyInstaller hook.
- History playback fails to decode: verify the QtMultimedia hook/plugins are in
  the bundle (`PySide6.QtMultimedia` in `hiddenimports`); WAV/MP3 are best tested.
- HTTPS certificate errors: verify `certifi` is collected and its `cacert.pem`
  is present in the bundle.
- Stale build artifacts: `--clean` resets the cache; delete `build\` and
  `dist\` before rebuilding if the spec changed substantially.
- Build outputs (`build/`, `dist/`) should not be committed. They are generated
  locally and are intentionally absent from source control.
