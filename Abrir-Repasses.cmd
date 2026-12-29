@echo off
setlocal
where pyw >nul 2>nul
if not errorlevel 1 (
    start "" pyw -3 "%~dp0AtualizarEAbrir.pyw"
    exit /b
)
where pythonw >nul 2>nul
if not errorlevel 1 (
    start "" pythonw "%~dp0AtualizarEAbrir.pyw"
    exit /b
)
where py >nul 2>nul
if not errorlevel 1 (
    py -3 "%~dp0AtualizarEAbrir.pyw"
    if errorlevel 1 pause
    exit /b
)
where python >nul 2>nul
if not errorlevel 1 (
    python "%~dp0AtualizarEAbrir.pyw"
    if errorlevel 1 pause
    exit /b
)
echo Instale o Python 3 pelo site oficial: https://www.python.org/downloads/windows/
echo Depois, abra este arquivo novamente.
pause
