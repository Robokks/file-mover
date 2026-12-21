@echo off
setlocal
cd /d "%~dp0"
where py >nul 2>&1 || (echo Install Python 3.12 with the Windows launcher first. & exit /b 1)
where cargo >nul 2>&1 || (echo Install Rust stable from https://rustup.rs and reopen the terminal. & exit /b 1)
py -3.12 -m venv .venv || exit /b 1
call .venv\Scripts\activate.bat
python -m pip install -r requirements.txt || exit /b 1
cargo build --release --manifest-path native\Cargo.toml || exit /b 1
copy /Y native\target\release\filemover-copy.exe native\filemover-copy.exe || exit /b 1
python -m unittest discover -s tests -v || exit /b 1
python -m PyInstaller --noconfirm --clean --windowed --onefile --name FileMover --add-data "ui;ui" --add-binary "native\filemover-copy.exe;native" app.py || exit /b 1
echo Built: %CD%\dist\FileMover.exe
