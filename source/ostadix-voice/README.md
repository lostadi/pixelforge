# Ostadix Voice

A phone voice assistant for Termux. Talk naturally, hear the reply, and continue speaking in hands-free mode. Ask it to open an app, show a settings page, adjust media volume, or help with the visible screen. Codex handles requests through the existing ChatGPT sign-in; local assistants provide bounded drafting and review. Google's Gemma 4 E2B is enabled as the persistent local helper, with verified inference on this phone's Tensor G5 TPU through LiteRT-LM. The explicitly enabled background optimizer uses that same model to assess phone telemetry and can reversibly reduce the priority of its own AI host threads. The existing Huihui llama.cpp profiles remain CPU options. Continuous speech uses the installed Ostadix native Android bridge with on-device transcription and offline TTS; reviewed one-shot dictation still uses Termux:API; no paid OpenAI voice API is enabled. The terminal preserves your input around live output, and an optional browser interface is available.

The app is in `~/ostadix-voice`, outside your existing `~/OSTADIX` and `~/Ostadix-lang` repositories. Both repositories and their local changes are left untouched.

## Launch on this device

Python, Node, Codex, Termux:API and its speech commands are installed. **Use a normal Termux session, not `su`/root.** The app refuses root launches. Typing `c` automatically stops the previous interface and opens it in this terminal, preserving saved history. The two interfaces share a single-instance lock to protect the same history.

Start a conversation:

```sh
c
```

`c` opens continuous voice by default. The microphone stays open while the assistant thinks or speaks. Live words appear above the input line; finalized phrases are sent automatically. Speaking during playback interrupts the spoken answer while keeping capture active. Follow-ups reach the active Codex turn. `c --voice` is an explicit equivalent; `c --text` opens without recording, and `/voice on` enables it later.

Say **“stop listening”**, type `/stop`, press Ctrl-C, or use **Stop** on the Ostadix Voice notification to close capture. `/quit` closes the interface and its audio service. `/cancel` cancels the task and pauses queued speech for review. The microphone does not start from the background optimizer or at boot.

**Approve all is on by default.** Commands, edits, phone actions and MCP work proceed without individual approval prompts. `/approvals off` enables individual decisions; `/approvals on` restores automatic approval. This choice persists. The browser has an **Approve all** switch. Commands have the normal Termux account's access and can use the existing `su` grant when needed; changing this app setting does not grant permissions beyond what Android or root already permits.

In text mode, empty Enter or `/talk` records one reviewed draft; Enter sends it. `/speaker` tests output, `/hear` repeats the latest answer, and `/audio` shows measured native audio capabilities. `/mute` and `/unmute` remember spoken replies off/on without closing continuous capture. `c --no-audio` starts in text mode with playback disabled.

The terminal opens with a two-line welcome and the selected project's name. Routine task and audio states update in the input prompt; a compact local/NPU status appears there when space permits. `/status` shows full model, service and workspace details. Errors and approval requests remain visible. Successful internal local-tool receipts and full output are available in `/logs`; the conversation view omits routine confirmations and duplicate assistant result dumps. `/help` shows everyday controls, and `/help all` lists every control.

In voice mode, typed and spoken follow-ups are delivered to the active turn. Speech is saved before delivery. If delivery is uncertain, it remains saved for review rather than being sent twice; check `/history`, then `/send` to retry or `/discard`. A restart never automatically replays uncertain speech. In text mode, typed messages during a task remain a draft for the next turn.

`c` verifies the installed OSTADIX repository/MCP pair, then opens the phone assistant without fetching updates or starting a build. Run `c --update-ostadix` when you want to update it; a new upstream revision may take several minutes to build. The first launch selects the example workspace; later launches remember the workspace and selected conversation. Use `c /absolute/path/to/project` to select another file workspace. Phone controls are available independently of that workspace. Keep Termux foreground while using voice.

`/quit` saves and exits; the local model, already-submitted local jobs and enabled optimizer remain running. `c` restarts the interface here automatically. `/optimizer status` inspects background monitoring; `/optimizer off` disables it and restores its owned priority changes. `/approve ID` and `/deny ID` decide one displayed action; recognized speech cannot execute these approval controls. `/logs` shows full tool output, `/history` shows the conversation, `/sessions` and `/use NUMBER` switch conversations, and `/new subdirectory` stays within the selected file workspace. `/inspect welcome.txt` checks a local file without a cloud call; `/ostadix` checks the connected MCP and revision.

**Audio evidence on this phone (2026-10-06):** a synthetic PCM test returned 27 partial results and two finalized utterances from one uninterrupted on-device recognition session, including with the probe app's microphone permission denied. A physical native microphone/TTS test captured 95,040 samples during 5.935 seconds of playback, with zero dropped samples, microphone unsilenced, and AEC/noise suppression reported enabled. Capture and the foreground service stopped cleanly afterward. See [ASR evidence](runtime/asr-probe/verification.json) and [simultaneous audio evidence](runtime/asr-probe/duplex-capture-verification.json). These tests establish streaming recognition and simultaneous capture/playback; actual human double-talk accuracy and acoustic echo rejection still require conversation testing. ASR use of the NPU has not been established; local Gemma NPU inference is verified separately.

The native service shows Android's microphone indicator and a Stop notification. It releases audio when the terminal disconnects. Native capture requires the installed on-device recognizer and does not silently fall back to cloud speech or the old alternating listen/reply loop. [Native transport build and lifecycle](android_voice/README.md). Manual Termux:API dictation/playback retains its separate bounded service cleanup.

`~/.local/bin/c` works through the existing shell PATH, and `~/.zshrc` loads the
matching alias in each new zsh session (including zsh inside tmux, if installed).
Shell startup only makes the shortcut available; type `c` to launch the app.
The launcher bypasses shell `codex()` wrappers and does not change Codex settings.
On Termux, its Codex child receives the Termux CA bundle and the existing
loopback proxy configuration from `~/.config/tinyproxy/codex.conf`, unless proxy
settings are already supplied. The proxy starts on demand when a Codex connection
needs it. This carries over the shell helper's network setup without importing
its project, profile or approval settings. Existing ChatGPT sign-in is reused.

If `c` says Codex is missing even though a root shell can run it, check the
installation from the regular Termux session. On this device the npm launcher
and its native package had been installed as root with Android file labels that
prevented the Termux app from accessing them. Restoring the Termux ownership and
labels on those package files fixed discovery; adding another PATH entry was
unnecessary. The bridge now distinguishes a missing command from a present but
inaccessible launcher. Normal Termux UID **and** its Android security context
were used to verify `codex-cli 0.153.4`, the existing ChatGPT sign-in, and the
app-server handshake. No new sign-in or API key was needed.

In manual mode, repeated Enter presses keep an active recording running.
Wait for `Heard:` before pressing Enter to send. With no saved draft, Enter or
`/talk` during a task or spoken playback queues one capture. It starts after the
task and playback finish, with a short pause for the speaker tail; its result
still needs your review and explicit send. `/stop` cancels queued capture as well
as current audio. The prompt shows **Stopping audio** while teardown is pending
(`[stopping audio]` in plain mode). Android's `Service not stopped: was not running.`
response counts as an already-stopped service; actual stop failures still report
uncertainty. Recognition retains the complete API response so structured errors
cannot become a speech draft. A capture started in one conversation stays attached
to that conversation if you switch while it is listening.

A failed task restored on launch is labeled as saved history, and the prompt
returns to **Ready**. Plain mode prints `[ready for a new request; previous task failed]`.
Codex connects when you send
a request; restoring history does not retry it. New connection failures remain
visible as current failures. Quitting during a task now records an interrupted
task before closing Codex, preventing an ordinary `/quit` from being recorded as
an unexpected disconnect.

The equivalent full hands-free launcher command is:

```sh
cd ~/ostadix-voice
python launch.py --voice "$PWD/example-workspace"
```

## Phone controls

Use ordinary requests such as **“Open Calculator,” “Show sound settings,” “Go home,”** or **“Set media volume to 5.”** The agent can discover installed package names and check the phone's actual volume range. It can also inspect accessible text and controls on the visible screen when needed for your request. Password-field contents are omitted.

Opening apps or a settings page, Home/Back, reading the screen and changing media volume are bounded controls that follow your request directly. Opening settings does not change a setting. Tapping, swiping and typing in another app follow the saved action policy: automatic by default, or one `/approve ID` decision when approve-all is off. When reviewing an action in Termux, return to the inspected app within 12 seconds; input waits for that exact window. These actions require a recent, single-use screen token tied to the current conversation, and the focused window must still match. A token cannot prevent content from changing inside the same app; the agent must read the screen again to verify the result. Text insertion supports printable ASCII, excludes passwords, and does not press Enter. Automated input into Termux itself is blocked.

These controls use fixed Android commands and the phone's existing root grant where required; the app still runs as the normal Termux user and does not grant permissions or change security settings. Media volume reads fall back to Android’s media service using the existing root grant if Termux:API is unavailable; a timed-out change is never replayed through another backend. Screen access can fail for apps that hide their hierarchy or when the focused display cannot be identified. Android accepting a command is not proof that the intended screen appeared. There is no general messaging/calling API. The separately enabled background optimizer below handles resource telemetry and its own host priorities; it does not operate other apps or read their content.

The agent receives its voice and phone-control guide on every new or resumed conversation. It uses reserved `@voice` and `@phone` tool routes internally, so you do not need to type those commands or provide project files describing the interface. Local helper assistants remain limited to drafting and review; the main agent owns phone actions.

## Resident local assistants

The enabled local model is Google's official **Gemma 4 E2B compiled for Tensor G5**, a 3,113,545,589-byte `.litertlm` model. Repeated TPU requests, residency across an idle interval and recovery after an engine exit are verified below. This is Google's Gemma model, separate from the Huihui Gemma GGUF profile. Codex remains the cloud agent and can delegate bounded tasks to the local service. [Official Tensor G5 model](https://huggingface.co/litert-community/gemma-4-E2B-it-litert-lm/blob/main/gemma-4-E2B-it_Google_Tensor_G5.litertlm)

The previous CPU selection, [Huihui MiniCPM5 2B abliterated](https://huggingface.co/huihui-ai/Huihui-MiniCPM5-2B-abliterated), remains installed as a pinned, SHA-256-verified [GGUF conversion](https://huggingface.co/mradermacher/Huihui-MiniCPM5-2B-abliterated-GGUF) in Q8_0. [Huihui LFM2.5 1.2B Instruct abliterated](https://huggingface.co/huihui-ai/Huihui-LFM2.5-1.2B-Instruct-abliterated) and the other profiles below are also retained as CPU options. Their llama.cpp runtime was compiled natively from commit `254b177307b14d055bbe4c050c9c441a1e06d8a4`; the CPU manifests retain their original Huihui and conversion revisions. The separate TPU artifact has its own Google provenance and checksum; selecting it does not relabel a Huihui model as TPU-compatible.

In the earlier CPU trials on this Pixel 10 Pro, MiniCPM5 Q8 measured **12.62 generated tokens/second**, **102.84 prompt tokens/second**, and about **4.77 GiB peak resident memory**. LFM2 Q8 measured 23.09 generated tokens/second, 219.70 prompt tokens/second and about 2.39 GiB peak resident memory. Both used two generation threads and four batch threads. The installed LFM2 F16 version measured 7.47 generated tokens/second. These are historical short CPU measurements, not comparisons against Gemma on the TPU or sustained thermal or battery benchmarks. Weight file size is smaller than actual runtime memory use.

In a seven-task local-worker smoke trial, MiniCPM5 passed six checks and LFM2 passed four. MiniCPM5 followed the sorting and code-replacement instructions that LFM2 missed. Both failed the arithmetic question; this small, single-sample trial does not establish general reasoning reliability. Actual prompts, answers, usage and timings are saved in `runtime/model-trials/comparison.json` and its linked raw reports. MiniCPM5 uses the [upstream sampling settings](https://huggingface.co/openbmb/MiniCPM5-2B) (`temperature=1.0`, `top_p=0.95`, `min_p=0.0`) and disables thinking through its chat template for bounded worker tasks. Preflight token counting and generation use identical template settings.

```text
/local status          Model, readiness and queue status; no cloud request
/local ask REQUEST     Run one local-only task (up to 512 output tokens)
/assistants            List this conversation's persistent assistants
/assistant create helper reviewer
/assistant guide helper Check assumptions and give concise answers
/assistant ask helper Review this proposed plan: ...
/assistant read helper Read guidance, saved notes and the latest result
/assistant pause helper
/assistant resume helper
/assistant cancel helper
/workers               List this conversation's workers
/workers read ID       Read a saved result; a unique ID prefix is accepted
/workers cancel ID     Cancel one worker
/workers cancel all    Cancel this conversation's workers
/local stop            Disable recovery, cancel local work and unload the model
/local start           Enable recovery and load the model
```

Typed requests, confirmed manual voice drafts and recognized hands-free requests go to Codex. For delegation, ask it to use local assistants for a specific task, such as independent reviews of a short function. One-shot workers receive the task and any explicitly attached small workspace files. Persistent assistants also receive saved guidance, compact notes and the prior draft when reviewing. They have no shell, file-editing, network or recursive delegation tools. Codex remains responsible for checking their output; the saved action policy applies to commands and file changes.

For example: “Create a local assistant named reviewer, guide it to check edge cases, assign a review of this function, and let it continue locally.” Codex receives reserved `@local assistant` tools for create/list/assign/guide/read/pause/resume/cancel. This creates an actual saved identity and daemon-owned assignment, not a prompt telling Codex to keep itself running. You can also use `/assistant` commands directly without calling Codex. Quote names containing spaces.

Each conversation can retain 16 named assistants, up to 128 across the service. They share the same model; the selected NPU profile permits one active inference at a time. Assignments draft, then review/refine their answer, using two steps of at most 512 output tokens by default. Codex can request one to four steps, up to 2,048 requested output tokens per assignment; all steps count against its six-job/4,096-token request allowance. Assignments expire after 15 minutes. Task text is limited to 2,000 characters, saved guidance to 600 and saved notes to 1,000, and the combined rendered request must also fit the selected model's token context. The coordinator retains a 1,400-character result excerpt and the original job IDs for full `/workers read` output. Preview truncation is always marked. Lists omit long context to keep Codex's context use bounded.

Guidance applies to the next step or assignment. Pause finishes the current step before waiting; cancel stops it immediately. Resume uses only the original assignment's remaining budget. When an assignment finishes, the assistant waits for another explicit assignment. It does not invent new goals, execute its output, spawn copies, or call Codex. Saved notes are untrusted context, and the models can make factual and arithmetic mistakes.

The selected NPU pool has **one active job and eight waiting jobs**. Each job has a **1,280-token context**, including its formatted prompt and output allowance, at most **512 output tokens**, and a 120-second deadline. Oversized prompts fail visibly instead of being silently shortened. `/local status` reports the selected model and its actual limits; retained CPU profiles have different capacities. One Codex request may create at most six jobs and request 4,096 local output tokens in total. Single-job result text returned to Codex is capped at 3,000 UTF-8 bytes and marked if truncated. Assistant reads return their stored 1,400-character result excerpt plus up to 600 characters each of guidance and saved notes. The daemon retains up to 64 KiB per original job result. The global queue and execution limits also apply to direct `/local ask` requests.

Codex connects only after an explicit request and releases its app-server process two seconds after completion. The next request resumes the saved thread. Each request is capped at 32 tool calls and ten minutes. These limits bound work; they are not a guarantee about the account's remaining Codex allowance. No timer, worker completion or status check starts another cloud turn. `/cancel` stops the current request and its outstanding local jobs; `/quit` closes Codex while leaving the local service available.

The daemon uses a private Unix control socket. The selected NPU backend communicates with one resident native engine through private process pipes; it opens no inference web server. Explicitly selected CPU profiles use an API-key-protected llama-server bound to `127.0.0.1`. No browser opens for local inference. State and results live in `~/.local/state/ostadix-voice-local/` with private permissions; named assistants have a separate SQLite database under `assistants/`. Model weights, source and build artifacts live under `~/ostadix-voice/runtime/`. Identities, guidance and saved results persist on disk across daemon and phone restarts. Unfinished assignments are marked interrupted and never replayed automatically; inspect their results and assign explicitly to continue.

`local_service.py` supervises the daemon as the normal Termux user. It adopts an existing daemon, allows one engine, and retries failed starts with delays from one to 30 seconds. `/local stop` persists the disabled choice, pauses the optimizer and restores its owned priority changes; ordinary launches and both recovery hooks respect it. `/local start` enables the service again and resumes the optimizer if its separate enabled choice remains saved. The installed `~/.termux/boot/70-ostadix-local` script resumes enabled services through Termux:Boot without starting Codex or replaying interrupted assignments. The optimizer may then submit its separately authorized recurring local analyses. Termux:Boot has been opened on this device; Android reports `stopped=false` and `notLaunched=false` (recorded in `runtime/boot-setup.json`). Earlier local-service-only setup used no wake lock; the enabled optimizer now maintains the expiring lease described below. No Android battery exemption is applied. Opening `c` resumes enabled services. The additional root guardian is intended to recover them after process loss while respecting Android force-stop; actual phone reboot and screen-off behavior remain untested.

A named assistant `helper` is already waiting in the current example-workspace conversation. After restarting the interface with `c`, use `/assistants` to see it, `/assistant ask helper YOUR TASK` for local-only work, or ask Codex to guide and assign it. New conversations have their own assistant identities.

Outside the interface:

```sh
c --local-status      # Does not start Codex or perform an OSTADIX update
c --start-local       # Start the model and return while it loads
c --stop-local        # Stop the model and its unfinished jobs
c --no-local          # Skip automatic local startup; does not stop an existing daemon
```

To explicitly select the retained MiniCPM5 Q8 CPU profile from a normal Termux shell:

```sh
cd ~/ostadix-voice
c --stop-local
python setup_local_model.py --model minicpm5
c --start-local
```

To switch between CPU GGUF profiles, replace `minicpm5` with any profile in the table below. These installer profiles do not select the Google Tensor NPU artifact. Each profile selects its installed quantization automatically. For example, `python setup_local_model.py --model gemma4` selects the installed Gemma Q6. Bare `python setup_local_model.py` retains the original LFM2 Q8 default for compatibility. LFM2 F16 is also already downloaded; select it with `--model lfm2 --quantization F16`. Downloads are reused after checksum verification, and an unchanged native build requires no recompilation. Setup needs Termux Git, CMake, Ninja and Clang. Stop the local service before changing the manifest, then start it again. Downloads and model activation do not invoke Codex or a paid API.

Eight Huihui abliterated model profiles are installed and tested through the native runtime. The Google-family trial uses [Gemma's open weights](https://ai.google.dev/gemma/docs/core/model_card_4), specifically Huihui Gemma4 E2B v2; it is not a local Gemini service. NeoHorse is a Qwen3.5 derivative. These are phone-sized representatives, not every published model or quantization. All weights have pinned revisions and SHA-256 verification. The six new downloads total 17.38 GB.

| Installer profile | Huihui family | Quantization | Mechanical checks | Seven-task time | Peak model RSS |
| --- | --- | --- | ---: | ---: | ---: |
| `lfm2` | LFM2.5 1.2B | Q8_0 | 4/7 | 11.0 s | 2.38 GiB |
| `minicpm5` | MiniCPM5 2B, previous CPU selection | Q8_0 | 6/7 | 16.9 s | 4.75 GiB |
| `gemma4` | Gemma4 E2B v2 | Q6_K | 6/7 | 23.8 s | 4.08 GiB |
| `qwen35` | Qwen3.5 2B | Q8_0 | 6/7 | 17.3 s | 4.15 GiB |
| `granite41` | Granite4.1 3B | Q6_K | 5/7 | 37.1 s | 5.59 GiB |
| `llama32` | Llama3.2 3B | Q6_K | 5/7 | 51.5 s | 5.20 GiB |
| `neohorse` | NeoHorse 1 4B | Q5_K | 6/7 | 62.4 s | 6.62 GiB |
| `spark` | Spark X2.5 4B | Q4_K_M | 5/7 | 51.8 s | 5.42 GiB |

These are seven tiny tasks, one sample per model, using family-specific sampling. Times include prompt processing and service overhead, and are not tokens/second. Phone load and temperature were uncontrolled. LFM/Mini memory values are sampled lifetime high-water marks; the other six were monitored every quarter second. They are operational checks, not a general ranking or battery benchmark.

Manual review found errors that the mechanical scores missed: Qwen invented an ongoing investigation, and Spark misstated the failure count and omitted `return` from its proposed function body. NeoHorse alone answered this arithmetic example correctly, but added forbidden JSON fences and was substantially heavier and slower. That CPU trial selected MiniCPM5 for responsiveness and instruction following; the Huihui Gemma GGUF was an alternative with lower observed memory use. Every model made at least one mistake. Read the complete prompts, answers, manual review and measurement caveats in `runtime/model-trials/all-model-comparison.json`; provenance and source evidence are in `runtime/model-survey.json`. Those historical trials did not download a TPU artifact; the separate Google TPU model was added in the verification below.

### Tensor G5 TPU

**The Tensor G5 TPU backend is verified, enabled and resident on this Pixel 10 Pro.** The initial probe ran as Termux UID 10402 using Google's precompiled Gemma 4 E2B Tensor G5 artifact. It answered `5` to “What is 2 plus 3? Answer with only the number.” Engine initialization took 3.356 seconds and the measured generation call took 0.258 seconds. This single short response establishes execution, not a throughput, quality, power or sustained-performance comparison.

The evidence is in [`runtime/npu/evidence/probe-20261004T070129Z/`](runtime/npu/evidence/probe-20261004T070129Z/). It includes the successful output, native dispatch logs and sampled TPU telemetry: the hardware activity counter advanced from 3 to 6 to 9, a new vendor Tachyon service client appeared, and the inference process mapped both the Google Tensor dispatch library and the device's TPU library. The earlier 2.1.6 dispatch attempt failed engine creation rather than producing an answer. Backend flags alone are not the evidence for acceleration. CPU tokenization, embeddings and orchestration remain part of this NPU pipeline; the whole application does not run on the TPU.

The installed model is `runtime/npu/models/gemma-4-E2B-it_Google_Tensor_G5.litertlm`, pinned to repository revision `b3ca0d2f076785a8f4b2219ddbd2bdb99954eae1`, with SHA-256 `af1082986639ecde7db95d91be6fe54f8b6b458104734c5bafc204e69d6852dc`. The public model uses Apache-2.0 and is already compiled for this SoC; no local Tensor SDK compiler or gated model download was needed. A GGUF CPU profile cannot be passed directly to this runtime. [Official artifact and checksum](https://huggingface.co/litert-community/gemma-4-E2B-it-litert-lm/blob/main/gemma-4-E2B-it_Google_Tensor_G5.litertlm), [Google's NPU workflow](https://developers.google.com/edge/litert/next/litert_lm_npu)

The working native pair is the Android arm64 `liblitert-lm.so` from [LiteRT-LM v0.16.0's C API 0.1.0 archive](https://github.com/google-ai-edge/LiteRT-LM/releases/download/v0.16.0/litert_lm_c_api-0.1.0.zip) and `libLiteRtDispatch_GoogleTensor.so` from [LiteRT v2.2.0's NPU runtime archive](https://github.com/google-ai-edge/LiteRT/releases/download/v2.2.0/litert_npu_runtime_libraries.zip). The published C API binary expects the dispatch ABI header used by 2.2.0, despite the older source revision named by the v0.16.0 checkout; 2.1.6 produced `Unsupported dispatch runtime version`. This pairing was checked against actual binary layouts and inference, not inferred from release names.

The native child's `LD_LIBRARY_PATH` includes its private runtime directory and `/vendor/lib64`, allowing it to load the existing device `libedgetpu_litert.so`. This is a process-local library search path. The probe did not alter global shell configuration, SELinux policy, Android permissions or system/vendor files. Root-readable telemetry was used to observe hardware activity; the inference process itself ran as the ordinary Termux user.

The resident engine uses LiteRT-LM's Conversation API to apply Gemma 4's correct chat template, creating a separate conversation for each bounded helper task while retaining the same initialized engine. The NPU service does not automatically fall back to a CPU model: initialization and inference failures are reported, and interrupted work is not replayed. CPU auxiliary operations within the verified NPU pipeline remain expected.

The [persistent service trial](runtime/npu/evidence/persistent-20261004T072727Z/report.json) returned `5`, a two-sentence explanation of a telephone and `READY` through the same engine PID 21490. That engine remained ready across a 30-second idle interval. Deliberately terminating only the owned test engine exercised recovery: the supervisor started engine PID 22491, which answered `7` to a fresh request. The final status reported the NPU backend enabled, supervised and ready. Matching [service observation](runtime/npu/evidence/service-observation-20261004T072727Z/report.json) and [sampled telemetry](runtime/npu/evidence/service-observation-20261004T072727Z/telemetry.ndjson) record both engine lifetimes and hardware evidence.

The service keeps one initialized engine ready for requests and lets the TPU idle between them. The explicitly enabled optimizer below also requests short periodic analyses; it does not continuously generate tokens to keep the accelerator busy. Termux:Boot and the additional optimizer guardian are installed for enabled services, but actual recovery after a physical phone reboot and sustained screen-off operation remain untested. Android force-stop is respected. No battery-life improvement or uninterrupted background availability has been established.

## Always-on local optimizer

The optimizer is explicitly enabled on this phone. It samples battery, temperature, thermal severity, memory and CPU pressure every **10 seconds** and asks the resident Gemma NPU model for an assessment at most once every **60 seconds**, only when the local queue is idle. Each analysis has a **96-output-token** limit and uses the existing single NPU engine. It keeps running after `/quit` or `c --stop`. It does not start Codex, use cloud reasoning, capture microphone audio, inspect screen content or create assignments for named assistants.

```text
/optimizer                         Inspect status; also /optimizer status
/optimizer on                      Enable with the balanced objective
/optimizer on performance          Prefer retaining baseline host priority
/optimizer on battery              Consider lower priority while unplugged
/optimizer off                     Disable and restore owned priority changes
/optimizer history                 Read recent observations and actions
```

The same controls work directly from the normal Termux shell without opening an interface or checking for OSTADIX updates:

```sh
c --optimizer-status
c --optimizer-history
c --start-optimizer
c --start-optimizer --optimizer-objective battery
c --stop-optimizer
```

Status and history are read-only and never start the monitor or model. Enabling the optimizer also enables the local model service. Status includes its objective, phase, latest observation, model decision, last action and journal of managed effects. Terminal controls run independently of cloud tasks and audio. Disabling is saved before shutdown waits, so recovery cannot undo the user's stop choice. `/optimizer off` leaves the local model available for explicit tasks; `/local stop` unloads it and pauses monitoring too. `/cancel` and `/stop` retain their conversation-task and audio meanings and do not disable this separately enabled monitor.

The model may return only strict JSON containing a `normal` or `eco` recommendation and a short reason. Truncated, malformed or CPU-backend results are rejected. A fixed local policy checks fresh telemetry and limits changes to the CPU scheduling priority of the verified, owned NPU host's threads. `normal` restores their captured baseline; `eco` increases nice by 5, reducing CPU priority. Critical heat or very low unplugged battery can select a bounded increase of 10. Ordinary changes require 30 seconds of consistent conditions and a 60-second cooldown. Critical conditions bypass those delays. Priorities never exceed their original baseline. The tuner verifies process/thread identities and current priorities before each write, records the baseline and verifies readback; restoration preserves intervening external changes. CPU affinity, frequency, voltage, thermal protections and other apps' priorities are unchanged. The NPU pipeline's CPU-side work can be affected by host priority; this control does not directly change TPU frequency.

Fixed root helpers read resource telemetry and maintain only the dedicated `ostadix_npu_optimizer` kernel wake lease, renewed with the 10-second samples and expiring after **30 seconds without renewal**. The monitor releases it when stopped; a crash cannot leave this lease held indefinitely. This supports the intended screen-off monitoring behavior and can increase battery use. No battery exemption, global security change or background microphone service is installed. The root-owned bootstrap guardian at `/data/adb/ostadix-optimizer/guardian.py`, started by `/data/adb/service.d/82-ostadix-npu-optimizer.sh`, checks every 15 seconds and resumes only enabled services. It respects both saved disable choices and Android's explicit Termux force-stop state. The guardian drops to ordinary Termux UID 10402 and its app security context before running application code; the monitor and model run under that identity. A private Unix control socket uses `SO_PEERCRED` to verify the monitor's identity when Android hides cross-process `/proc` entries.

Configuration, current status, the priority journal and bounded observation/action history live in `~/.local/state/ostadix-voice-local/optimizer/`. The monitor retains its latest 1,024 history events and prunes only its own completed job records; conversation jobs and named assistants' results are preserved. These records contain resource readings and short local model assessments, not app content.

**Verified on this phone:** the [first autonomous analysis](runtime/optimizer/first-autonomous-analysis.json) completed on the already resident NPU engine PID 22491, returned a `normal` recommendation and reported `backend: litert-npu`, with no cloud call. A separate real [priority round-trip](runtime/optimizer/priority-roundtrip.json) changed five owned host threads from nice 0 to 5, restored all five to 0 and confirmed unchanged affinity. The subsequent [autonomous lifecycle trial](runtime/optimizer/verification.json) switched temporarily to the battery objective: the NPU model recommended `eco`, the monitor changed all five host threads to nice 5 after the policy waiting period, and affinity stayed unchanged. Killing only that monitor exercised guardian recovery in 8.965 seconds, with all five priorities restored and the same NPU engine still loaded. Explicit disable released the dedicated wake lease, and a separate lease expired without renewal after a 32-second wait. Balanced mode was re-enabled and completed another NPU analysis. These checks establish control and recovery, not an optimization benefit. Physical reboot, sustained screen-off availability and performance or battery benefits have not been measured.

The final ordinary-Termux regression run completed **450 tests: 449 passed, one Android filesystem hard-link test skipped**. See the [test log](runtime/test-optimizer-suite.log). A real terminal session exercised `/optimizer status`, `/optimizer history` and `/quit`; the monitor and NPU engine remained running after the interface closed.

## Local companion check-ins

The companion is enabled on this phone. It can initiate a short learning question while you use the phone, then discuss your reply through the resident Gemma NPU model. Use `/companion on` to resume it after disabling or snoozing. It checks that the default display is awake and unlocked, an Android-classified touch or button event occurred within **120 seconds**, and Do Not Disturb is off. Unknown or stale activity readings suppress delivery. The check runs again immediately before a notification is posted; a device-state change during Android's delivery remains possible.

Automatic questions are separated by at least **30 minutes**, limited to **four per day**, and paused while one question awaits your reply or dismissal. They wait for an idle local model queue. Questions and replies use a dedicated quiet Android notification and can appear in the terminal when its input and audio are idle. The companion does not activate the microphone, speak unexpectedly, read other apps' screen or notification contents, send cloud requests, or execute generated commands. It uses coarse activity timing and optional battery/temperature readings, plus its own conversation history.

```text
/companion status              Inspect check-in and delivery status
/companion read                Read the latest message
/companion reply YOUR MESSAGE  Continue the conversation on the local NPU
/companion snooze              Pause for one hour
/companion snooze 120          Pause for two hours
/companion dismiss             Dismiss the current question
/companion off                 Disable check-ins and clear their notification
/companion on                  Enable or resume check-ins
```

Outside the interface, use `c --companion-status`, `c --companion-read`, `c --start-companion`, or `c --stop-companion`. Reply through `/companion reply ...` inside `c`. Ordinary typed requests and the existing voice conversation still route to Codex; use the companion reply control for the local conversation.

Tapping its notification is configured to open Termux's main screen. If the interface is closed, type `c`, then `/companion read` or `/companion reply ...`. The tap action is fixed; model text is never a shell action. Physical tapping has not yet been verified. Notification delivery is reported as verified only when Android's record for this companion's exact key and current message matches; an accepted API call with unavailable readback is reported as unconfirmed. Android retains any notification-channel settings you choose.

The companion runs inside the existing optimizer monitor and requires that monitor and the local NPU service to remain enabled. `/quit` leaves it running; `/optimizer off` or `/local stop` pauses the underlying loop. `/companion off` disables only companion interactions. Enabling the companion also enables those local services. Its state lives in `~/.local/state/ostadix-voice-local/companion/`; the conversation retains its latest 40 messages. Notification messages do not establish that the user saw or read them.

The [live companion trial](runtime/companion/verification.json) generated a learning question on the resident NPU and verified its quiet Android notification while the phone was awake, unlocked and recently used. A separate local-reply trial returned a CPU-priority explanation in 2.493 seconds, with Android delivery suppressed for that isolated test. A real `c` session displayed the pending question automatically and preserved it after `/quit`. Notification subprocesses restore only validated Android runtime metadata required by Termux API; the model daemon’s environment remains restricted.

Final companion validation under ordinary Termux completed **513 tests: 512 passed, one Android filesystem test skipped**. See the [final test log](runtime/companion/final-suite.log).

Continuous voice and automatic approval validation (2026-10-06): the [regression suite](runtime/continuous-voice-tests.log) ran **634 tests: 633 passed, one Android filesystem check skipped** under ordinary Termux UID and SELinux context. Focused native lifecycle tests also passed after the final teardown fix. [Real launcher checks](runtime/continuous-voice-launch-verification.json) exercised text startup, approval controls, saved policy, automatic session replacement and clean quit in 1.406 seconds. [Native shutdown evidence](android_voice/stop-verification.json) confirmed microphone release in 0.128 seconds with explicit acknowledgement. No cloud inference was used in these checks.

Conversation-flow validation (2026-10-05) completed **533 tests: 532 passed, one Android filesystem test skipped**, using ordinary Termux UID and its Android security context. Coverage includes compact interactive output, lossless logs, assistant result delivery, drafts entered during a task, queued microphone capture, explicit cancellation and silent-recognition retries. A live `c` session verified startup, compact help, the NPU-ready prompt and clean exit. Audio transitions used simulated recognition/playback; physical voice timing remains unverified. See the [test log](runtime/companion/conversation-flow-tests.log) and [verification record](runtime/companion/conversation-flow-verification.json).

## Managed OSTADIX tools

The agent is instructed on every new or resumed thread to prefer OSTADIX when its actual capabilities fit the task. It discovers capabilities and tool schemas, prefers `o_execute` for supported work, and can use other advertised MCP tools. Simple file inspection still uses the scoped file tool. Capability failures must be reported before a fallback; an advertised tool or accepted background job is not proof of successful execution.

The MCP and native runtime are built from the **same upstream commit** of [lostadi/OSTADIX](https://github.com/lostadi/OSTADIX), with matching backend and executable paths. Ordinary startup verifies the installed repository revision, tracked files and executable hashes locally. Only `c --update-ostadix` checks upstream and builds updates. A new pair replaces the active manifest only after locked Cargo builds and harmless parse/execution health checks succeed. A failed update reports an error and leaves the previous pair installed; `c` can still open it if verification succeeds. If no verified pair is installed, `c` gives the install/repair command without closing an existing interface. It does not claim the installed version is the latest upstream.

```sh
c                    # Open using the verified installed pair
c --offline          # Compatibility option; same startup behavior as c
c --update-ostadix   # Fetch/build/verify the latest pair, then exit
```

`--offline` remains accepted for existing shortcuts; cloud reasoning still needs a network connection. Updates take effect on the next app launch. After verifying the installed pair, `c` automatically closes any existing interface for that state directory and launches a fresh one. OSTADIX updates and Codex do not run from the local-model boot hook.

OSTADIX runs as a private stdio subprocess, connected through the existing `workspace` tool's reserved `@ostadix` route. It shares the same conversation, approvals and recorded results as speech and ordinary commands. No MCP listener or global Codex MCP registration is added. Status, tool schemas, `o_capabilities` and `o_guide` are read-only discovery routes; other model-requested MCP calls follow the saved action policy: automatic by default, or reviewed when approve-all is off, including diagnostics and job operations. The proposal shows the exact effective arguments and repository revision. The launcher also runs a fixed harmless health check when preparing a new pair. Where a tool accepts `cwd`, it defaults to the selected workspace and cannot select an outside directory. Approved execution still has the Termux account's privileges; it is not a filesystem sandbox.

One MCP connection is retained per local conversation while the app runs. Background job handles belong to that connection and cannot be resumed after an app or phone restart. `/cancel` requests native cancellation of tracked jobs, including after the model turn has ended, and reports failures or uncertain outcomes. Completed changes and remote effects are not undone, and disconnected execution is never automatically replayed.

## Optional browser interface

`c --browser` selects the earlier browser interface, automatically stopping the previous interface first. Browser mode starts a loopback server and opens Chrome; its physical Android launch remains unresolved on this device. Terminal mode avoids this path entirely. For the full command use `python server.py --workspace "$PWD/example-workspace" --open`. Browser speech has separate microphone permissions and audio restrictions.

To work on your own project, replace the `--workspace` value with its absolute directory. This flag is required. Subprojects inside that root can be selected under **Project & connection**; changing to a broader root requires stopping and relaunching explicitly. The example workspace is an ordinary persistent folder, not temporary storage.

If the browser is closed but the server is still running:

```sh
python ~/ostadix-voice/server.py open
```

The pairing capability is delivered in a URL fragment, removed immediately by the browser, and exchanged for an HttpOnly cookie. It is not an OpenAI credential. The server does not print it or request URLs to logs.

## Sign-in and billing

This device reported `codex-cli 0.153.4` and `Logged in using ChatGPT`. A subsequent live request through the app returned `Voice connection OK.` under the normal Termux UID and Android security context. This proves that request worked; future requests still depend on connectivity and account allowance.

The app requires Codex's existing ChatGPT sign-in, which consumes the account's Codex plan allowance. It refuses API-key accounts and does not buy credits or silently switch billing methods. If sign-in expires, use the supported browser/device flow in Termux:

```sh
env -u LD_PRELOAD codex login --device-auth
```

Never paste credentials into chat. Codex manages its credential cache and token refresh; this app does not read or copy its tokens. ChatGPT sign-in and usage-based API-key access are distinct authentication and billing paths. [Official authentication documentation](https://learn.chatgpt.com/docs/auth)

No OpenAI API key was created and no API voice service was enabled. Live Codex checks use the existing ChatGPT sign-in and its allowance. Local LiteRT-LM NPU inference and the retained llama.cpp CPU profiles require no cloud account. Official OpenAI voice options include browser WebRTC sessions and server-side controls. Those require their own authorized credentials and billing; a ChatGPT subscription does not automatically fund general API usage. This app uses Android native speech in terminal mode and browser speech in browser mode. [Official voice overview](https://developers.openai.com/api/docs/guides/audio), [WebRTC setup](https://developers.openai.com/api/docs/guides/voice-webrtc)

## What runs here

Inspection found native **Android 17 / Termux**, an aarch64 Android kernel, about 43 GiB free, and no proot environment markers. The coding session itself ran as **UID 0 under KernelSU**; the regular Termux user is UID 10402. The app refuses root launches. Android Chrome and Termux:API are installed. Microphone, media-player and TTS command wrappers are installed; the user has also confirmed actual terminal recognition and spoken replies. PulseAudio was unavailable. Desktop Chromium/Firefox and a browser automation runtime were not installed.

An actual regular-UID test exposed a Termux loader issue: the installed static Codex binary fails with `unexpected e_type: 2` when the Termux exec preload directs it through Android's linker. The bridge explicitly invokes the installed Node launcher and removes `LD_PRELOAD` only from that child environment; it does not change global settings. Version, sign-in, terminal tests and live Codex inference subsequently succeeded with both UID 10402 and the actual Termux Android security context. Chrome launch still needs a phone interaction check; the user has confirmed manual terminal microphone input and audible replies. The ordinary command executor retains the Termux preload for script compatibility. Direct standalone CLI commands may need `env -u LD_PRELOAD codex ...` on this installation.

The earlier OSTADIX `expected absolute path: "--o-backend"` failure was traced to the Termux exec shim: a worker's self-relaunch resolved to Android's linker. The managed MCP process tree omits only the `libtermux-exec` preload so native workers can relaunch correctly; other preload entries and global shell settings are preserved. The managed build and agent smoke check below establish whether that pair is healthy.

The documented first-party mobile Remote interface connects to a Mac or Windows computer. It does not establish support for this phone as the persistent execution host, so it was not configured. [Official Remote requirements](https://learn.chatgpt.com/docs/remote)

This app uses Codex's documented stdio app-server: initialize, start/resume threads, start/interrupt turns, receive tool results and completion events. Dynamic tools are an **experimental** protocol feature. The installed 0.153.4 protocol was generated and exercised against a loopback model fixture. Codex retains the reasoning loop and conversation history; the browser does not run an independent speaking agent. Native local tools, plugins and arbitrary MCP servers are restricted in this child process so they cannot bypass the workspace executor. Native edit approval requests are denied. Your normal Codex configuration files are not edited. [Official app-server protocol](https://learn.chatgpt.com/docs/app-server)

## Files, approval and commands

* `read` and `list` access only the explicitly selected workspace. Descriptor-relative file operations reject path traversal, symlinks, hardlinks, special files, and common credential/configuration paths.
* `write` and `delete` run automatically by default, or display a proposal and wait when approve-all is off. Files changed after inspection must be reread before modification. Atomic writes are capped at 1 MB; reads are paged. Nested directory creation uses a command governed by the same policy.
* **Ordinary shell commands run automatically by default.** With approve-all off, each proposed command waits for an individual decision. The effective argv is recorded, and execution starts in the selected workspace with a reduced environment. Commands time out after at most 120 seconds. Output is stored as text, with an 8 MB cap; reaching the cap stops the command and reports the limit. The model gets the final 24 KB and is told if it is only a tail; recorded output is available on screen.
* Android kernel isolation is **not available here**. Codex's sandbox probe failed with `bwrap: Creating new namespace failed`; the Landlock ABI probe returned ENOSYS. The app does not change security settings to work around this. Commands have the Termux account's broader filesystem/network access for that invocation, plus existing root access when invoked through `su`. A working directory is not a sandbox. The saved policy governs action review; Android permissions remain applicable.
* `/stop` controls terminal audio; browser **Stop speech** controls browser audio. `/cancel` / **Cancel task** requests Codex interruption, denies pending actions, terminates the ordinary local process group and requests cancellation of tracked OSTADIX jobs. Cancellation does not undo completed writes. A process that deliberately detaches, or an external service started by an approved command, cannot be guaranteed to stop. An MCP disconnect or timeout is reported as an uncertain outcome, not success.

HTTP binds only to `127.0.0.1`. All data/tool APIs require browser authentication. Mutations also require the exact Origin, JSON content type and a custom header; Host and Fetch Metadata checks reject cross-site requests and DNS rebinding. There is no browser endpoint for submitting raw shell commands. Approval is tied to a live request and cannot be replayed after restart. The interface uses `textContent` for untrusted output and a restrictive content security policy.

The public entry page permits a top-level `GET /` navigation from another app or site, including Android browser intents. This follows the [Fetch Metadata navigation distinction](https://www.w3.org/TR/fetch-metadata/); it grants no authentication or API access. Cross-site embedded pages, fetches and API requests remain blocked. If an older running server shows “Cross-site requests are not allowed” when `c` opens Chrome, press **Ctrl-C** in its Termux session and run `c` again to load the fix.

Credential files are excluded from file tools, command environments omit API keys, and recognized credential patterns are redacted before app persistence/display. This is not a universal secret scanner: do not approve a command whose purpose is to dump private credentials. Treat conversation files as private, since they contain project content.

## Persistent state and restart

Project files stay in the selected workspace. App state lives outside it, by default:

```text
~/.local/state/ostadix-voice/
  sessions.sqlite3     projects, conversations, requests, approvals, tool logs
  sessions.sqlite3-*   SQLite journal files while running
  browser.json         private browser pairing capability
  server.lock          single-server lock
```

The state directory uses mode 0700; the database and pairing file use 0600. Keep state outside any exposed workspace. Codex's own durable thread records remain in its standard `CODEX_HOME` (normally `~/.codex/`). The app database stores their thread IDs. Terminal speech drafts, selected conversation and launch workspace are saved in SQLite. Browser drafts and request IDs use localStorage. The saved conversation is on the device, shared by both interfaces. Unsubmitted text still being typed in the terminal is not autosaved; a recognized speech draft is.

The managed repository, native binaries and update metadata are separate from conversation state:

```text
~/ostadix-voice/runtime/ostadix/
  current.json          active verified revision, binary paths and hashes
  checkouts/<commit>/   matched source, backends and compiled runtime/MCP
  build-<revision>.log  local build output
  update.lock           prevents concurrent update attempts
```

These files survive closing the interface and phone restarts. They do not preserve live MCP connections or resumable background job handles. Tool results already recorded in SQLite remain available; inspect them before deciding whether interrupted work should run again. Existing repositories and global installed OSTADIX wrappers are not replaced.

Closing a tab does not cancel the task. Closing/restarting the server preserves files and recorded history. An unfinished task is marked interrupted, pending approvals expire, and commands are **never automatically replayed**. When you send another request, Codex resumes the recorded thread. Inspect partial results first; cancellation and process death are not transactional rollback.

To start or restart the interface in your current Termux shell, just run:

```sh
c
```

If another terminal or browser interface is using the same state directory,
`c` automatically stops it, waits for its session lock, and starts here. This
also handles suspended sessions by requesting shutdown and then resuming the
process so its cleanup can run. Saved conversations, drafts and workspace
selection are preserved;
active Codex work is interrupted, as with `/quit`. The resident local model and
already-submitted local jobs and enabled optimizer remain running. Use
`c --stop-optimizer` to disable monitoring and restore its owned priority changes,
or `c --stop-local` to stop the local model and pause monitoring too.
`c --stop` remains available to close the interface without starting
another one. Stopping an already-stopped interface succeeds without starting any
services or checking for updates. If shutdown takes too long, the command reports
that it is still pending and keeps the session lock intact; wait and retry.

Inside terminal mode, `/quit` also saves and exits. Ctrl-C only requests audio
stop there; it does not exit or cancel the task. In browser mode, Ctrl-C in the
server terminal exits. If Android killed the process, run `c` again.
`c --state-dir /absolute/private/state` selects a separate store; use
`c --stop --state-dir /absolute/private/state` to stop that interface and keep
using the same option to recover it. Browser mode also supports a custom server
`--port`.

## Android speech and background behavior

Continuous terminal voice uses the installed native Android helper, an on-device speech model and offline TTS. The helper was installed and granted microphone/notification access on this phone as part of setup. Reviewed one-shot dictation still uses the Termux:API app and matching CLI; that recognizer or keyboard may use its provider’s network service. The native continuous path has no online ASR fallback. Android can suspend applications or silence capture for another recorder; `/audio` reports measured state. The local model’s boot hook does not open the microphone; launching `c` explicitly starts the foreground voice conversation, and `c --text` does not.

The following controls and browser restrictions apply only to optional browser mode:

1. Use Chrome on the same phone. `http://127.0.0.1` is the intended local origin. Do not enable insecure-browser flags, remote debugging, or a public tunnel.
2. Allow microphone permission both in Android's settings for Chrome and in the site's permission prompt. Termux's microphone permission is unnecessary for this browser-based path.
3. Tap **Test speaker** to establish a user gesture and check the installed Android voice and media volume. If automatic audio is blocked, tap **Hear latest**. Bluetooth routing and device mute/volume need a physical test.
4. Speech recognition is browser-dependent and may use the browser vendor's cloud service. It is not guaranteed offline. If recognition is absent or fails, use the Android keyboard microphone in the request box, then **Send request**. The UI reports microphone denial, missing audio capture, and recognition network errors. [Web Speech limitations](https://developer.mozilla.org/en-US/docs/Web/API/SpeechRecognition)
5. Recognition displays interim text; **Tap to talk** also stops current speech. Always-listening wake words, simultaneous streaming speech conversation, automatic acoustic barge-in, and OpenAI Realtime audio are not implemented. Stop speech remains available independently of task cancellation.
6. Android may suspend Chrome or kill Termux in the background. Keeping Termux visible, or choosing appropriate battery settings yourself, may help; it is not a guarantee. The local-model supervisor and boot hook do not supervise Chrome or start browser speech. No battery exemption was configured. The explicitly enabled optimizer's expiring wake lease supports resource monitoring, not browser or microphone lifecycle management. Clearing Termux data or uninstalling it can delete its private files.

## Tests and acceptance evidence

Silent-capture repair (2026-10-04): **24 focused audio tests passed** under normal
Termux UID 10402 and its Android security context. A normally completed, successful
empty/no-match recognition response now follows the bounded hands-free retry path
without an unnecessary service-stop request that could itself fail and pause voice
mode. Tests cover resource release before notification, the retry delay, explicit
stop, transport errors and timeout cleanup. The installed Termux:API version is
0.53.0; its [recognition service](https://github.com/termux/termux-api/blob/v0.53.0/app/src/main/java/com/termux/api/apis/SpeechToTextAPI.java)
finishes the IntentService request after returning the capture result. These tests
used simulated audio and do not establish physical microphone or speaker acceptance.

Persistent NPU update (2026-10-04): **363 Python tests ran: 362 passed, one Android hardlink fixture skipped**, under ordinary Termux UID 10402 and its actual SELinux context ([suite log](runtime/test-npu-suite.log)). Six additional native protocol tests passed. The real local service completed consecutive tasks and survived a 30-second idle interval with one engine PID, then recovered after a deliberate owned-engine termination and answered a fresh task. The [persistent integration report](runtime/npu/evidence/persistent-20261004T072727Z/report.json) and [hardware observation](runtime/npu/evidence/service-observation-20261004T072727Z/report.json) retain the evidence. Two installed `c` PTY launches, `/local status` and `/quit` preserved the same NPU engine PID 22491. Invoking the installed boot resume hook also retained that engine ([terminal and resume evidence](runtime/npu/evidence/persistent-20261004T072727Z/terminal-and-resume.json)). A two-step named assistant completed its draft and review on that same resident engine ([saved result](runtime/npu/evidence/persistent-20261004T072727Z/named-assistant.json)). A physical reboot and sustained thermal or battery behavior were not tested.

Phone-assistant update (2026-10-04): **341 tests ran: 340 passed, one Android hardlink fixture skipped**, under UID 10402 and the actual Termux SELinux context. Coverage includes two-turn hands-free conversation with simulated audio, pause/draft/session isolation, the UI acknowledgement bridge, bounded phone commands and volume fallback, screen tokens, exact approvals, cancellation and foreground return. A real signed-in Codex check used `@voice on` successfully and read **media volume 17/25** through `@phone volume`; its microphone and speaker were simulated and no phone setting was changed. The installed `c` takeover test passed for active and suspended sessions, preserving history and an independently scoped session. App opening and raw UI gestures have automated fixture coverage; this update did not perform them on the user's current screen.

Explicit live probes (normal Termux): `python tests/integration_phone_assistant.py` uses two signed-in Codex requests and reads volume, with simulated audio; `python tests/integration_takeover.py` tests isolated terminal restarts without inference or audio. The physical repeated-listening loop and immediate audible interruption remain user acceptance checks.

Termux interface and audio repair (2026-10-04): **147 focused tests ran: 146
passed, one Android hardlink fixture skipped**, under the regular Termux UID and
Android security context. Coverage includes saved mute, conversation-scoped
recognition, complete API error handling, bounded audio cleanup and cancellation
finishing its database writes before shutdown. The installed-command takeover
integration passed again for both active and suspended interfaces, retaining
history and leaving separately scoped sessions running. Live speaker commands
completed. Those automated captures encountered an Adaptive Sound microphone
conflict; the later user transcript confirms successful native recognition and
audible replies. The new continuous loop and immediate audible stop still need
physical acceptance checks; simulated tests do not establish those outcomes.

Automatic restart and connection repair (2026-10-04): **120 focused tests passed,
one Android hardlink fixture skipped**, under the normal Termux UID and security
context. `tests/integration_takeover.py` verified that the installed `c` replaces
both running and suspended interfaces, preserves the selected conversation and
saved file result, and leaves a separate state directory's interface running.
The native Codex account check failed with the original ordinary-shell environment
and succeeded with the repaired child environment. One isolated live text request
then returned **`Connection OK.`**, with status `idle` and zero tool calls, using
the existing ChatGPT sign-in.

Persistent-assistant verification (2026-10-02): the final full suite ran **201 tests: 200 passed, one Android hardlink fixture skipped**, under the normal UID 10402 and actual Termux security context (`runtime/test-suite-final.log`). A load-sensitive MCP transport timeout from the earlier run passed both alone and in this complete rerun. A final batch-cancellation response-size repair also passed all **35 coordinator/delegation tests** (`runtime/test-assistant-final.log`), including maximum Unicode context, so cancellation cannot overflow the control response after succeeding.

The live Codex persistence check made exactly two workspace tool calls to create and assign an assistant. Codex then finished and its process exited while local work continued; both local draft/review steps completed after the interface closed (`runtime/persistent-integration.json`). No generated command or file action was approved. This check used the existing ChatGPT sign-in and its Codex allowance.

The installed `c` command also passed a real PTY trial: create/guide/ask a named assistant, exit while it is active, reopen the saved identity/results, and preserve a partially typed `/status` during asynchronous completion. It created no Codex thread or cloud event (`runtime/persistent-ui-integration.json`). A native fault trial killed only the test daemon during its own local assignment: the same supervisor recovered the model, the identity/guidance survived, and unfinished work was interrupted without replay. Explicit stop stayed disabled through a resume attempt, then explicit enable restored the model (`runtime/local-recovery-integration.json`). The prepared `helper` identity survived these restarts. Boot-script invocation reuses the same daemon; a physical reboot was not performed.

Local assistant/interface verification (2026-10-02): the combined Python suite ran **161 tests: 160 passed, one skipped** under UID 10402 and the actual Termux `untrusted_app_27` security context. The skipped fixture needs Android to permit hardlink creation. Coverage includes bounded delegation, idle Codex release and thread resume, local cancellation during a stalled HTTP stream, no cloud wake on completion, two active/eight waiting jobs, restart without replay, immediate stop/start serialization, token-limit truncation, delayed Codex reply isolation, model provenance and sampling validation, input-context checks, and real pseudo-terminal input preservation. Native model benchmarks and API checks are recorded in `runtime/local-benchmark.json` and `runtime/model-trials/`; they use actual local model inference, not a model fixture.

Live integration used the existing ChatGPT sign-in and the real local GGUF: Codex submitted one calculator job, read its result `42`, replied `The local assistant returned 42.`, and released its process after completion. Exactly two workspace tool calls were made; the local model remained loaded (`runtime/local-integration.json`). A separate real pseudo-terminal launch through the installed `c` command ran `/local ask` and returned `15` while preserving a partially typed `/status` command. It created no Codex thread or cloud request (`runtime/local-ui-integration.json`). That trial used mocked audio; the later user transcript confirms manual microphone input and audible terminal replies.

Repair verification (2026-10-02): **90 Python tests passed** in the maintenance shell. Under UID 10402 and the actual Termux `untrusted_app_27` security context, **89 passed and one was skipped** because Android blocks creation of the hardlink test fixture; the hardlink rejection test passed in the maintenance shell. The installed `c` command was also exercised in that normal app context in a real pseudo-terminal: `/ostadix` connected to the managed MCP, an actual file was inspected, and relaunch recovered the same selected project, conversation and recorded result. The earlier six mocked browser control tests were not rerun for this terminal-only repair.

Real Codex integration through the terminal, rerun in the normal Termux app security context, returned actual **OSTADIX numeric result `2`** from `o_execute`, denied deletion/native edits, resumed the same thread in a new app-server process, propagated HTTP 401 while retaining history, and cancelled a running process. In the earlier baseline, a separate native MCP test cancelled a real background job after its model turn had ended: `state=cancelled`, `child_reaped=true`, `logs_drained=true`; the child PID disappeared, and graceful MCP shutdown passed. Those regression tests used local model fixtures and mocked audio. A subsequent live, text-only request through the production bridge and existing ChatGPT sign-in returned **`Voice connection OK.`**, with final status `idle`, under normal Termux app permissions. No tools were requested for that live check. That check did not exercise physical audio. The later user transcript confirms manual microphone input and audible replies; immediate audio stop remains unverified.

```sh
cd ~/ostadix-voice
python -m unittest discover -s tests -p 'test_*.py' -v
node tests/test_ui.cjs
python tests/probe_codex.py
python tests/integration_codex.py --terminal --python-smoke
python tests/integration_codex.py --terminal --ostadix-mcp
python tests/integration_mcp_jobs.py
python tests/integration_launcher.py
```

The `--ostadix-mcp` command uses the verified managed pair and routes the fixed harmless `o_execute` request through the real Codex app-server and the terminal's approval/result path. The model and audio are local fixtures. The test harness approves only its exact harmless proposal; the production app asks the user.

Verified and activated upstream revision `11b9a748362795887d4f4709eaeb84c00b955458`: fourteen runtime binaries and the MCP were built with locked dependencies from that checkout. MCP initialization exposed 21 tools. Both parse and execution health checks passed; the actual execution returned:

```json
{"ok":true,"type":"number","value":{"t":"number","v":{"kind":"int","v":"2"}}}
```

This shows the native result fields; full execution evidence and cleanup metadata are returned through the agent. The old installed-runtime failure was traced to the Termux exec preload; the managed MCP child environment now applies the verified workaround without changing global settings.

| Acceptance criterion | Evidence and remaining work |
| --- | --- |
| 1. Speak a request and hear an answer | The user confirmed actual `/talk` recognition and audible replies in the terminal. Scoped file reads passed through the real Codex tool protocol. The new hands-free repeated-turn loop still needs a physical phone acceptance check. |
| 3. Close/reopen and recover project, files, conversation | Personally tested authenticated HTTP reopen, full server restart, preserved cookie/selection/history, and the same Codex thread resumed in a fresh app-server process. Actual Chrome tab reopening still needs the phone check. |
| 4. Stop speech separately from task cancellation | Personally tested independent UI control wiring, real process termination, cancellation while approval is pending, and actual native MCP background-job cancellation after the model turn ended. Physical playback stopping needs your test; detached external work is not guaranteed cancellable. |
| 5. Network/auth failure is truthful and state recoverable | Personally tested failure events, retained requests/results/thread IDs, browser draft retention, stable retry IDs, and an actual HTTP 401 from the local fake model through Codex. No real credential was invalidated. |
| 6. Destructive request needs approval | Personally tested no mutation before approval, denied deletion preserving the file, approved fixture writes/deletion, changed-file invalidation, and denial of Codex's native edit path. |
| 7. Discover OSTADIX and run harmless example through agent | Personally tested the managed executable at `runtime/ostadix/checkouts/11b9a748362795887d4f4709eaeb84c00b955458/mcp/ostadix_lang_mcp_server/target/release/ostadix-mcp`. Its `o_execute` returned native numeric **2** through real Codex and the terminal approval/result path. Reasoning and audio were local fixtures. |

There was no criterion 2 in the supplied numbered tests. The browser control tests mock audio/DOM APIs; they are **not** a rendered-browser, microphone, screenshot or accessibility audit. Browser plugin and desktop Playwright browser were unavailable on this Android host.

For the new phone-assistant acceptance pass: run `c --voice`, speak two requests across consecutive replies without pressing Enter, then say “stop listening.” Try “Open Calculator” and “Show sound settings,” checking the actual screen. Use `/stop` during playback to check audible interruption, and run `c` again to check automatic takeover and history recovery. These physical checks complement the simulated voice and phone-control tests. File-command approval and cancellation can be checked separately with disposable fixture files; browser mode has separate speech controls.

## Installation elsewhere

Python **3.11+** and a working authenticated **Codex CLI** are required. Node is needed for the npm launcher. Continuous voice requires the native helper in `android_voice/`, compatible Android on-device recognition, microphone permission and an offline TTS voice. This helper is installed on this phone; its APK is built with the existing local Android toolchain. Reviewed dictation uses `pkg install termux-api` and the matching Termux:API app. A generic Linux Codex npm package is not proof of Android compatibility. Terminal text mode does not require the Android audio helper. The optional browser uses its separate Web Speech path. No pip packages or frontend build step are needed.

Managed OSTADIX updates also need Git, Rust/Cargo, a native compiler/linker and Python for the harmless backend smoke check. On Termux, install these with `pkg install git rust clang python`, then run `c --update-ostadix`. The source and build caches use several GiB of storage. The installed Rust toolchain on this device was reused. Building or fetching OSTADIX does not call a paid model API.

The tested Codex version is 0.153.4; the app rejects other versions until explicitly revalidated and updated in `agent.py`. Re-run the protocol and native-edit-denial tests after any upgrade: experimental tool schemas and model tool catalogs can change. Unsupported protocol/authentication fails visibly; the app does not silently disable approval or turn on full filesystem access.
