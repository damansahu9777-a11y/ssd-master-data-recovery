@echo off
REM ============================================================
REM  Partition Data Recovery v3.0.0 - Windows 10/11 Build Script
REM  Builds optional C++ fast_scanner.dll + standalone .exe
REM ============================================================

echo [1/4] Checking Python environment...
python --version || (echo Python 3.10+ not found! & exit /b 1)

echo [2/4] Installing dependencies...
python -m pip install --upgrade pip
python -m pip install -r requirements.txt pyinstaller

echo [3/4] Compiling optional C++17 fast_scanner.dll (if g++ available)...
where g++ >nul 2>nul
if %ERRORLEVEL% EQU 0 (
    g++ -O3 -std=c++17 -shared native\fast_scanner.cpp -o native\fast_scanner.dll -static-libgcc -static-libstdc++
    if %ERRORLEVEL% EQU 0 (
        echo Built native\fast_scanner.dll successfully!
    ) else (
        echo Warning: C++ compile failed; app will use pure-Python fallback.
    )
) else (
    echo Note: MinGW g++ not found. Skipping DLL; pure-Python fallback works automatically.
)

echo [4/4] Building Windows executable with PyInstaller...
pyinstaller --clean ssd_master_recovery.spec
if %ERRORLEVEL% EQU 0 (
    echo.
    echo ============================================================
    echo  SUCCESS! Executable ready at:
    echo    dist\Partition_Data_Recovery.exe
    echo  Right-click and choose "Run as Administrator".
    echo ============================================================
) else (
    echo Build FAILED! Check error messages above.
    exit /b 1
)
