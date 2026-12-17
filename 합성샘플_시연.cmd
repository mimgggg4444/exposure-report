@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"
where python >nul 2>nul
if errorlevel 1 goto missing
python -B -X utf8 -m noout sample_site --consent --delay 0
if errorlevel 1 goto failed
echo.
echo 결과는 이 폴더의 reports\점검서.html 파일에서 확인하세요.
pause
exit /b 0
:missing
echo Python 3.10 이상을 설치한 뒤 실행하세요.
:failed
pause
exit /b 1
