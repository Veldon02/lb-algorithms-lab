@echo off
setlocal enabledelayedexpansion

REM ============================================================
REM  Pretty output (ANSI colors). Set NO_COLOR=1 to disable.
REM ============================================================
set "NO_COLOR=%NO_COLOR%"

REM Get ESC char for ANSI sequences
for /f %%A in ('echo prompt $E ^| cmd') do set "ESC=%%A"

if "%NO_COLOR%"=="1" (
  set "C_RESET="
  set "C_DIM="
  set "C_BOLD="
  set "C_OK="
  set "C_INFO="
  set "C_WARN="
  set "C_ERR="
  set "C_STEP="
  set "C_KEY="
) else (
  set "C_RESET=!ESC![0m"
  set "C_DIM=!ESC![2m"
  set "C_BOLD=!ESC![1m"
  set "C_OK=!ESC![92m"
  set "C_INFO=!ESC![96m"
  set "C_WARN=!ESC![93m"
  set "C_ERR=!ESC![91m"
  set "C_STEP=!ESC![95m"
  set "C_KEY=!ESC![97m"
)

REM ============================================================
REM  Defaults (override with args)
REM ============================================================
set "DEFAULT_RATE=1000"
set "DEFAULT_DURATION=10s"
set "DEFAULT_THREADS=2"
set "DEFAULT_CONNECTIONS=200"

REM Podman host alias for reaching ports published on the host:
set "DEFAULT_URL=http://host.containers.internal:8080/work"

REM wrk2 tool image (built separately)
set "DEFAULT_WRK_IMAGE=wrk2-tool:latest"

REM Syslog-written access log file on the host (bind-mounted from syslog container)
set "ACCESS_LOG_PATH=logs\haproxy_access.log"

REM Args
set "RATE=%~1"
set "DURATION=%~2"
set "THREADS=%~3"
set "CONNECTIONS=%~4"

if "%RATE%"=="" set "RATE=%DEFAULT_RATE%"
if "%DURATION%"=="" set "DURATION=%DEFAULT_DURATION%"
if "%THREADS%"=="" set "THREADS=%DEFAULT_THREADS%"
if "%CONNECTIONS%"=="" set "CONNECTIONS=%DEFAULT_CONNECTIONS%"

REM ============================================================
REM  Output folder
REM ============================================================
for /f "tokens=1-4 delims=:., " %%a in ("%time%") do (
  set "HH=%%a"
  set "MN=%%b"
  set "SS=%%c"
  set "MS=%%d"
)
set "HH=%HH: =0%"
set "RUN_ID=%date:~-4%-%date:~3,2%-%date:~0,2%_%HH%-%MN%-%SS%"
set "OUTDIR=results\run_%RUN_ID%"

mkdir "%OUTDIR%" >nul 2>&1

REM ============================================================
REM  Helpers
REM ============================================================
set "EXITCODE=0"
set "TOTAL_STEPS=7"

goto :main

:hr
echo !C_DIM!------------------------------------------------------------!C_RESET!
exit /b 0

:banner
call :hr
echo !C_BOLD!!C_KEY!Experiment runner!C_RESET! !C_DIM!(Podman + syslog file logging)!C_RESET!
call :hr
exit /b 0

:kv
REM Usage: call :kv "Key" "Value"
echo   !C_KEY!%~1!C_RESET! : %~2
exit /b 0

:step
REM Usage: call :step stepNumber "Title"
echo.
echo !C_STEP!!C_BOLD![STEP %~1/%TOTAL_STEPS%] %~2!C_RESET!
call :hr
exit /b 0

:ok
echo !C_OK![OK]!C_RESET! %~1
exit /b 0

:info
echo !C_INFO![INFO]!C_RESET! %~1
exit /b 0

:warn
echo !C_WARN![WARN]!C_RESET! %~1
exit /b 0

:err
echo !C_ERR!!C_BOLD![ERROR]!C_RESET! %~1
exit /b 0

:pause_if_needed
REM keep "pause" behavior but visually separated
echo.
echo !C_DIM!Press any key to continue...!C_RESET!
pause >nul
exit /b 0

:fail
REM Usage: call :fail exitcode "message"
set "EXITCODE=%~1"
call :err "%~2"
goto :cleanup

REM ============================================================
REM  Main flow
REM ============================================================
:main
call :banner

call :kv "Output folder" "%OUTDIR%"
call :kv "RATE" "%RATE% rps"
call :kv "DURATION" "%DURATION%"
call :kv "THREADS" "%THREADS%"
call :kv "CONNECTIONS" "%CONNECTIONS%"
call :kv "Target URL" "%DEFAULT_URL%"
call :kv "wrk2 image" "%DEFAULT_WRK_IMAGE%"
call :kv "Access log path" "%ACCESS_LOG_PATH%"

call :pause_if_needed

REM ===== Step 1: start infra via compose =====
call :step 1 "Starting infrastructure (podman compose up -d --build)"
call :info "Command: podman compose up -d --build"
call :info "Expected: HAProxy + syslog containers running, logs flowing to: %ACCESS_LOG_PATH%"
call :pause_if_needed

podman compose up -d --build
if errorlevel 1 (
  call :fail 1 "Failed to start infrastructure with podman compose."
)

call :ok "Infrastructure started."

REM ===== Step 2: prepare access log file (rotate/truncate) =====
call :step 2 "Preparing HAProxy access log file (snapshot + truncate)"
call :info "We snapshot previous log (if exists) and start a fresh file for current experiment."
call :pause_if_needed

if exist "%ACCESS_LOG_PATH%" (
  copy /Y "%ACCESS_LOG_PATH%" "%OUTDIR%\haproxy_access_before.log" >nul
  call :ok "Snapshot saved: %OUTDIR%\haproxy_access_before.log"
) else (
  call :warn "No existing %ACCESS_LOG_PATH% found (it should be created by syslog container)."
)

REM Truncate or create
echo. > "%ACCESS_LOG_PATH%"
if errorlevel 1 (
  call :fail 2 "Could not truncate/init access log at %ACCESS_LOG_PATH% (check permissions/path)."
)
call :ok "Access log initialized: %ACCESS_LOG_PATH%"

REM ===== Step 3: run wrk2 =====
call :step 3 "Running wrk2 (traffic generation)"
call :info "Command:"
echo   podman run --rm %DEFAULT_WRK_IMAGE% -t%THREADS% -c%CONNECTIONS% -d%DURATION% -R%RATE% --latency %DEFAULT_URL%
call :info "Output to %OUTDIR%\wrk2_output.txt"
call :pause_if_needed

podman run --rm %DEFAULT_WRK_IMAGE% -t%THREADS% -c%CONNECTIONS% -d%DURATION% -R%RATE% --latency %DEFAULT_URL% > "%OUTDIR%\wrk2_output.txt"
if errorlevel 1 (
  call :fail 3 "wrk2 failed. Check: %OUTDIR%\wrk2_output.txt"
)
call :ok "wrk2 finished. Saved: %OUTDIR%\wrk2_output.txt"

REM Allow syslog to flush to disk
call :info "Waiting 3 seconds for syslog to flush logs..."
timeout /t 3 /nobreak >nul

REM ===== Step 4: snapshot access log =====
call :step 4 "Capturing HAProxy access log for this run"
call :info "Copying %ACCESS_LOG_PATH% to %OUTDIR%\haproxy_access.log"
call :pause_if_needed

if not exist "%ACCESS_LOG_PATH%" (
  call :fail 4 "Access log file not found: %ACCESS_LOG_PATH%. Check syslog container + rsyslog.conf + HAProxy log config."
)

copy /Y "%ACCESS_LOG_PATH%" "%OUTDIR%\haproxy_access.log" >nul
if errorlevel 1 (
  call :fail 4 "Failed to copy access log into run folder."
)
call :ok "Saved: %OUTDIR%\haproxy_access.log"

call :info "Sanity check: counting lines containing 'ts=' ..."
find /c "ts=" "%OUTDIR%\haproxy_access.log"
call :pause_if_needed

REM ===== Step 5: aggregate =====
call :step 5 "Running Python aggregation"
call :info "Command:"
echo   python analyze_haproxy_logs.py "%OUTDIR%\haproxy_access.log" --outdir "%OUTDIR%\analysis" --exclude /stats --time-field tt
call :pause_if_needed

mkdir "%OUTDIR%\analysis" >nul 2>&1
python analyze_haproxy_logs.py "%OUTDIR%\haproxy_access.log" --outdir "%OUTDIR%\analysis" --exclude /stats --time-field tt
if errorlevel 1 (
  call :fail 5 "Aggregation failed (python analyze_haproxy_logs.py)."
)
call :ok "Aggregation completed."

REM ===== Step 6: summary =====
call :step 6 "Run completed (artifacts ready)"
call :kv "wrk2 output" "%OUTDIR%\wrk2_output.txt"
call :kv "HAProxy access log" "%OUTDIR%\haproxy_access.log"
call :kv "Summary CSV" "%OUTDIR%\analysis\summary.csv"
call :kv "Per-server CSV" "%OUTDIR%\analysis\*_per_server.csv"
call :pause_if_needed

REM ===== Step 7: cleanup =====
call :step 7 "Stopping podman compose and removing containers"
call :info "Command: podman compose down -v"
call :info "This will stop and remove compose containers + networks, and remove named volumes."
call :pause_if_needed

podman compose down -v
if errorlevel 1 (
  call :warn "podman compose down -v returned non-zero exit code. Check Podman state manually."
) else (
  call :ok "Compose stack stopped and removed."
)

set "EXITCODE=0"
goto :end

REM ============================================================
REM  Cleanup (runs also on failures)
REM ============================================================
:cleanup
echo.
call :hr
call :warn "Cleanup: stopping/removing compose stack (best-effort)..."
echo !C_DIM!podman compose down -v!C_RESET!
podman compose down -v >nul 2>&1
call :hr
goto :end

:end
echo.
if "%EXITCODE%"=="0" (
  echo !C_OK!!C_BOLD!DONE!C_RESET! !C_DIM!(exit code 0)!C_RESET!
) else (
  echo !C_ERR!!C_BOLD!FAILED!C_RESET! !C_DIM!(exit code %EXITCODE%)!C_RESET!
)
echo.
exit /b %EXITCODE%
