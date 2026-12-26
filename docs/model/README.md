# Run a Model evaluation

[English](README.md) · [简体中文](README.zh-CN.md) · [Documentation](../README.md)

A batch evaluates one or more systems on 12 tasks, with 3 independent trials per task. Plan for 36 trials per system and up to 9 model calls per trial. You can inspect every task and check a configuration before committing compute or buying inference.

For a shorter diagnostic, add `--single` to `intuiarch model init` in step 4. Each system runs 1 trial per task on routing seed 1 with full validation, scoring and blind review. In this mode the `trials` cohort of `intuiarch model run` accepts 1 to 18 concurrent jobs via `--jobs`. Choose concurrency based on provider capacity and available resources.

## 1. Explore a task

Follow the [installation steps](../../README.md). Run the examples in Bash from the repository root with the virtual environment active.

~~~sh
intuiarch model spec T03 | python -c 'import json, sys; print(json.load(sys.stdin)["spec"])'
intuiarch model providers examples/model-providers.json
~~~

The first command displays the task in plain text. Choose another ID from the [task catalog](tasks.md). The second checks a sample file locally. Neither command uses a model or hardware tools. To test an existing RTL design directly, see [single-design validation](validation.md).

## 2. Choose the systems

~~~sh
cp examples/model-providers.json providers.json
~~~

Edit the copy. Keep only the providers you intend to run, replace every placeholder model ID and configure any API endpoint. The [provider guide](providers.md) explains authentication and optional settings. For a single Codex system you can skip the file and its validation. Set `MODEL` to an available model ID and replace `--providers providers.json` at initialization with `--model "$MODEL" --effort max` if that model supports the selected effort. Repeat `--model` to compare multiple models.

~~~sh
intuiarch model providers providers.json --check-tools
~~~

This probes the selected CLI versions. It cannot confirm login, model availability or API connectivity.

## 3. Prepare the physical flow

Use a dedicated Linux account. Keep the private batch directory out of reach of solver tools and untrusted RTL. The [technology guide](technology.md) lists the required tools and explains the [flow lock](../../src/intuiarch/model/common.lock.json). **Check compatibility before planning a scored run.** Initialization compares executable hashes as well as versions.

Choose a fresh directory for the IHP SG13G2 views. The installer downloads the pinned files and checks their digests. For an existing installation, set `tech` to its absolute path and skip the download.

~~~sh
mkdir -p work
tech="$PWD/work/ihp"
bash scripts/ihp/install.sh "$tech"
~~~

~~~sh
umask 077
intuiarch model characterize --tech "$tech" --batch runs/sram
~~~

Check for `runs/sram/characterization.json`. Reuse this report only with the matching technology views. Keep `tech` set in the shell that runs the remaining steps.

## 4. Freeze and inspect the batch

Use a new directory for each batch. Set [scoring options](scoring.md) such as `--alpha` or `--limits` at this step. Initialization locks the systems, public task packets, scoring rules, input seeds, harness and tools. It makes no inference requests.

~~~sh
batch=runs/trials
intuiarch model init --batch "$batch" --tech "$tech" \
  --sram runs/sram/characterization.json --providers providers.json
intuiarch model spec T03 --batch "$batch"
intuiarch model status --batch "$batch"
~~~

The locked packet now includes the technology card. Check the task, units and limits before continuing. Keep `plan.json`, `blind.json`, `seeds.json`, model responses and design files private.

## 5. Collect designs

**This step calls the selected models and may incur charges.** Set the required credentials in the environment first.

~~~sh
intuiarch model run --batch "$batch" --tech "$tech" --cohort trials --jobs 2
intuiarch model status --batch "$batch"
~~~

Each trial starts from a blank design. C0 has one initial response. In C1 through C4, IntuiArch can run up to 2 public checks per window, 8 in total. Each model call has a separate 20-minute deadline covering reasoning and output. Every prompt states the limit. Public checks are timed separately. A timeout discards partial output. If token usage is unknown, the controller freezes further calls for that trial. The first window has a 120000 token cap, and the trial has a cumulative 600000 token cap, counting input and output.

After an interruption, repeat `run` with the same batch. The controller reuses saved receipts. A dispatched request without a receipt requires infrastructure review. Check `sealed` under `trials` before grading.

## 6. Grade, replay and read the reports

~~~sh
intuiarch model adjudicate --batch "$batch" --tech "$tech" --cohort trials --jobs 2 --physical-jobs 1
intuiarch model verify --batch "$batch" --tech "$tech" --cohort trials
intuiarch model score --batch "$batch" --tech "$tech" > "$batch/public.json"
intuiarch model score --batch "$batch" --tech "$tech" --private > "$batch/private.json"
intuiarch model predictions --batch "$batch" --tech "$tech" > "$batch/predictions.json"
~~~

The grader evaluates C0 and C4 under blind IDs on separate acceptance and review inputs. Each route seed has a shared 1 hour budget across both sets, including any eligible repair. `verify` replays saved evidence without contacting the models. Use `--jobs` from 1 to 4 and `--physical-jobs` from 1 to 2.

Check `public.json` for pass rates and publication blockers. In `private.json`, read `systems.<id>.score` for the overall score and `systems.<id>.score_bounds` for its bounds. Use `predictions.json` to inspect forecasting errors. See [scoring and interpretation](scoring.md) before comparing results.

## IntuiArch Model scores

![GPT-6.3 Astra Max 58.77, GPT-6.2 Astra Max 51.93, GPT-6.1 Sol Max 34.61, Gemini 4 Neon XHigh 25.06, DeepSeek V4.1 Flash 1214 19.66, GPT-6 Luna Max 11.47.](../assets/model-scores.png)
