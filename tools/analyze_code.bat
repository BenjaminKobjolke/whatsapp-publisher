@echo off
call "%~dp0run_code_analyzer.bat" main.py --verbosity minimal --output "code_analysis_results" --maxamountoferrors 50 --fail-on-warnings
exit /b %ERRORLEVEL%
