@echo off
REM Shared by the analyzer bats: runs a cli-code-analyzer script (first argument) from the
REM project root with the remaining arguments and returns its exit code.
setlocal
if not exist "%~dp0analyze_code_config.bat" (
    echo ERROR: analyze_code_config.bat not found.
    echo Copy analyze_code_config.example.bat to analyze_code_config.bat and set your CLI_ANALYZER_PATH and LANGUAGE.
    exit /b 1
)
call "%~dp0analyze_code_config.bat"

REM Only main.py accepts --language; the fixer scripts reject it.
set "LANGUAGE_ARGS="
if "%~1"=="main.py" set "LANGUAGE_ARGS=--language %LANGUAGE%"

pushd "%~dp0.."
REM %* starts with the script name, so it completes the quoted folder path.
"%CLI_ANALYZER_PATH%\venv\Scripts\python.exe" "%CLI_ANALYZER_PATH%"\%* --path "." --rules "code_analysis_rules.json" %LANGUAGE_ARGS%
set "RC=%ERRORLEVEL%"
popd
exit /b %RC%
