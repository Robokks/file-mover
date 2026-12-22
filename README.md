# FileMover v1.1.0

Windows desktop file watcher for industrial test rigs: Python + Rust + local HTML/CSS/JavaScript (PyWebView). No browser or web server required.

## Configure
1. Share a server folder through Windows SMB, grant the Windows user read/write access, and create dedicated destination subfolders.
2. Add one mapping per source/destination pair. Example: `D:\TestData\TDMS` -> `\\SERVER\TestReports\Rig01\TDMS`; `D:\Reports` -> `\\SERVER\TestReports\Rig01\Excel`. Destination folders must exist and cannot overlap other mappings.
3. Select extensions (.tdms, .mdp, .xls, .xlsx, .xlsm, .xlsb), quiet period (15 seconds default), and whether to include previous files. Select recursive to preserve nested folders.
4. Start watching. The scan runs every two seconds plus time needed for processing. Existing files, new files and modified files are synchronized. New-only mode records a baseline during the first successful scan and copies subsequent modifications/new files. Start-on-app-launch is optional; the program must remain open. Pause to edit mappings.

The dashboard shows each source volume and server share's reported free/total space (not necessarily physical server disk capacity; SMB can report quotas). Storage readings refresh every five seconds while the app is open, including when paused (subject to server response time). Warnings: 85% used (amber), 95% (red). Offline shares retry automatically; no source files are deleted.

## Transfer behavior
- Wait for unchanged size and mtime across the configured quiet period. A quiet period is **not** proof that a logger has finalized its TDMS file; configure it longer than normal write gaps, or have the producing application rename completed files into a watched directory.
- Copy to a temporary file in the destination directory, flush, verify SHA-256, check source stability and publish by rename/replacement. Does not provide a transactional snapshot of an actively written file. A producer that modifies a file without changing metadata may evade change detection.
- A previously copied file can be updated. An unrelated differing destination file is not overwritten. Resolve conflicts manually (move the conflicting server file away and let the watcher retry). Use dedicated destination subfolders and do not write there from other applications. Network filesystem behavior and concurrent writes can affect atomicity.
- The app is copy-only. Source deletions are not mirrored. No remote credentials are stored; uses Windows account/share permissions.
- SQLite history and mapping settings are persisted in `%LOCALAPPDATA%\FileMover`. Last 200 events are shown. Retry counters are cumulative events, not unique files. After abnormal termination, orphaned .filemover-*.part files may need manual cleanup.
- Rust native worker streams file bytes; Python manages scheduling, integrity checks and history. Source run can use Python fallback if Rust executable isn't built.

## Build
Install 64-bit Python 3.12, Rust stable (MSVC toolchain and required Visual C++ build tools) and Microsoft Edge WebView2 runtime. Run `Build_Windows.bat`. Output: `dist\FileMover.exe`. For source launch use `Run.bat`. GitHub Actions builds the Windows EXE and exposes it as a downloadable workflow artifact.

## Tests
`python -m unittest discover -s tests -v` validates previous, new and updated files, extension filtering, quiet timing, conflict handling, server recovery, durable history, multiple mappings, failed writes, and recreation of missing server files. Actual SMB and Windows GUI validation should be performed at the rig before production use.

## Transfer modes (v1.1)
Each folder mapping selects Continuous watcher, Interval based, Empty TXT trigger, or Delayed TXT trigger. Interval runs immediately at startup, then waits the configured seconds following completion of a cycle. A cycle waits for outstanding files to stabilize and retries failures without overlapping.
For a TXT handshake, create a separate trigger directory; in FileMover select it and a pattern such as Transfer*.txt. LabVIEW must close all files before creating an empty, unique marker (e.g. Transfer_000123.txt), ideally by renaming a temporary file after closing it. Shared trigger directory mappings must use the same pattern. The oldest marker is handled first; only a zero-byte matching TXT is removed when every enabled trigger mapping reports all eligible files synchronized. Original data is never deleted. Delay mode uses the marker's last modification time. A marker is a request to sync all configured eligible files, not a per-test manifest; continuously changing files may delay its acknowledgement. Do not modify or reuse markers while pending, and do not edit/disable mappings with pending markers.
Active SQL MDF/LDF/NDF database files are explicitly rejected. SQL-to-SQL record synchronization is not included in this build; native completed .bak files can be configured as ordinary file copies.
