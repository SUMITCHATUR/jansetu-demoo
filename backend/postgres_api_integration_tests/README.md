# Isolated live API browser verification

This harness is restricted to the already-migrated `jansetu_api_e2e_test_r2_20261217`
database, owned by `jansetu_api_e2e_test_role_r2` on `127.0.0.1:5432`. It validates
the explicit `JANSETU_POSTGRES_API_TEST_URL`, current database, role, owner, and
migration state before serving requests. It never runs migrations or deletes data.
Each browser run adds uniquely named synthetic records and leaves them in place.

The backend runs with a no-op lifespan, scheduler disabled, deterministic intake,
retrieval, embedding, and duplicate-detection stubs, mock notifications, and
non-loopback socket access blocked. Chroma access and Gemini calls fail closed.
Langfuse and action webhooks are unconfigured/disabled. The API listens only on
`127.0.0.1`.

Configure `JANSETU_POSTGRES_API_TEST_URL` in the environment of the backend and
browser-test processes before running them. Do not put its value in commands,
source files, logs, or chat. The value must use the dedicated `postgresql+psycopg`
URL and exact identity above.

Run the backend and frontend in separate PowerShell terminals:

```powershell
Set-Location C:\Users\SUMIT CHATUR\Hackfusion4\backend
python -m postgres_api_integration_tests.live_server --port 8000
```

```powershell
Set-Location C:\Users\SUMIT CHATUR\Hackfusion4
$env:VITE_API_BASE_URL = '/api'
npm --prefix frontend run dev -- --host 127.0.0.1 --port 5173 --strictPort
```

Then run the browser script in a third terminal that inherits the explicit test
database environment:

```powershell
Set-Location C:\Users\SUMIT CHATUR\Hackfusion4
node frontend\e2e\postgres_api_browser.mjs
```

The browser script requires an already-available Node `playwright` package; this
harness does not install dependencies. Stop both servers with Ctrl+C after the
script completes. The backend handles graceful shutdown and disposes its engine.
