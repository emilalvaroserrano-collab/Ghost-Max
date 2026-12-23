# Max operator capability screening
This is an isolated five-tool OpenCode test, using a synthetic Chrome screen and fake coordinates. No real desktop input, screenshots, credentials, browser or user files are used. It measures whether the exact selected provider/model/variant can call the tools in a grounded sequence and verify the final result; it cannot certify long desktop tasks.

Run from any directory with the local OpenCode CLI available:
```sh
python3 benchmarks/operator-capability/run.py 'maxos/max-computer-use-1#high'
python3 benchmarks/operator-capability/run.py 'openrouter/particle-ai/particle-1:free#max'
```
Only explicit free/local models are accepted. The launcher uses its own temporary project and an archived test session. The results and raw test logs are local under `~/.ghostpointer/operator-benchmarks` (or `MAX_BENCHMARK_OUTPUT`). A valid pass requires actual tool calls, valid ordering, verified synthetic result, and exit zero. Provider auth, rate, or quota failures are **not evidence of a model capability failure**. Store sanitized results in `web/operator-capabilities.json` for the optional Tested only dropdown filter. Test real Ghost Max foreground actions separately, with the user's permission and without interrupting other jobs.
