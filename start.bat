@echo off
REM QuantStrategy 一键启动脚本
REM 用法: start.bat [web|sync|backtest|test]
REM   web      - 启动 Web UI
REM   sync     - 跑每日数据同步(走 daily_job)
REM   backtest - 跑一个示例回测(MA Cross 600519 5年)
REM   test     - 跑全部测试

setlocal

set PROJECT_ROOT=%~dp0
cd /d "%PROJECT_ROOT%"

if not exist ".venv\Scripts\python.exe" (
    echo [ERROR] .venv not found. Run: python -m venv .venv ^&^& pip install -r requirements.txt
    exit /b 1
)

set PY=".venv\Scripts\python.exe"

if "%1"=="" goto menu
if "%1"=="web" goto web
if "%1"=="sync" goto sync
if "%1"=="backtest" goto backtest
if "%1"=="test" goto test
if "%1"=="init" goto init
echo [ERROR] Unknown command: %1
echo Usage: start.bat [web^|sync^|backtest^|test^|init]
exit /b 1

:menu
echo.
echo QuantStrategy 启动菜单
echo ========================
echo   web       - 启动 Web UI  (http://127.0.0.1:5000)
echo   sync      - 跑每日数据同步
echo   backtest  - 跑一个示例回测
echo   test      - 跑全部测试
echo   init      - 初始化数据库
echo.
set /p CHOICE="请输入命令: "
if "%CHOICE%"=="web" goto web
if "%CHOICE%"=="sync" goto sync
if "%CHOICE%"=="backtest" goto backtest
if "%CHOICE%"=="test" goto test
if "%CHOICE%"=="init" goto init
echo Invalid choice
exit /b 1

:init
echo === [init] 初始化数据库 ===
%PY% -m db.sqlite_db init
echo === [init] 同步交易日历 ===
%PY% -m data_pipeline.sync_runner calendar
goto end

:web
echo === [web] 启动 Web UI ===
%PY% web_app.py
goto end

:sync
echo === [sync] 跑每日数据同步(等效于 16:30 的计划任务) ===
%PY% -m scheduler.daily_job run-now
goto end

:backtest
echo === [backtest] 跑示例回测(MA Cross 600519 2020-2024) ===
%PY% -m backtest.run --strategy ma_cross --code 600519 --start 2020-01-01 --end 2024-12-31
goto end

:test
echo === [test] 跑全部测试 ===
%PY% -m pytest tests/ -v
goto end

:end
endlocal
