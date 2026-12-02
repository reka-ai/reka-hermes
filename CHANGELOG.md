# Changelog

Each release is a tagged commit on `main`. Update an installed plugin with
`hermes plugins update reka-provider`, then run `hermes model --refresh`.

## 1.1.0 (2026-12-02)

- The model list comes from Reka's model listing (`/v1/models`) for your key
  instead of a fixed list. The picker offers every listed model that can run a
  Hermes agent turn: not marked unready, text output, tool calling, and at least
  64K tokens of context. On 2 December 2026 that added Amazon Ergo (`ergo`),
  Kimi K3.1 Pro (`kimi-k3.1-pro`), GLM 5.3 (`glm5.3`) and DeepSeek V4.1 Flash 1017
  (`deepseek41-flash-20261017`), and dropped `deepseek4-flash`, which Reka no
  longer serves (HTTP 404).
- Context window, tool support, reasoning support, image input and reasoning
  levels come from the same listing. The last good listing is kept in
  `plugin-data/reka-provider/models.json` in Hermes's home (model IDs and
  capabilities only, never a key) and read at start, so a new session knows
  whether a model takes images before it sends one. It refreshes whenever Hermes
  lists models and at the first session start after it is a day old.
- A model whose listing declares no reasoning levels (Ergo) gets no
  `reasoning_effort` and no level picker; Ergo always thinks briefly.
- Hermes has the first listed model that accepts images (Qwen 3.8 27B) describe
  attached images for text-only models such as Ergo.
- The plugin now sends one request itself: `GET {endpoint}/models` with the key
  Hermes passes it, when Hermes lists models, meets a model it has not seen, or
  starts a session with a saved list over a day old.

## 1.0.4 (2026-11-18)

- Models follow Reka's retirements, so the picker offers five models:
  - `deepseek41-flash` (DeepSeek V4.1 Flash) replaces `deepseek41-flash-20261017`,
    which Reka retired on 2026-11-16. Same 1,048,576-token context window and
    image input.
  - `deepseek-v4-pro` is removed. Reka no longer serves it.
  - Both old IDs now get HTTP 404 `Unknown chat model` from Reka. If your
    default model is one of them, run `hermes model --refresh`, then
    `hermes model`, and choose a listed model.
- The README (also shown on the
  Hermes plugin catalog page) and the quickstart lead with the catalog install,
  `hermes plugins install reka-provider --enable` (Hermes 0.22.3 or later). They
  keep the GitHub install for Hermes 0.21.6 to 0.22.2 and explain how to switch
  a GitHub install to the catalog copy. They also explain that Enter at
  `hermes model`'s `REKA_API_KEY (or Enter to cancel):` prompt cancels.

## 1.0.3 (2026-10-23)

- The install-time `REKA_API_KEY` prompt hides the key as you type or paste it:
  `plugin.yaml` declares the key with `secret: true`, plus a description and a
  link to https://developer.reka.ai/keys. Supported since Hermes 0.21.6, the
  plugin's minimum version. No change to the provider code.

## 1.0.2 (2026-10-22)

- New model: `deepseek41-flash-20261017` (DeepSeek V4.1 Flash 1017), with a
  1,048,576-token context window, tool calling, reasoning and image input. It
  passed a live chat and a tool call through Hermes 0.22.2 before release.

## 1.0.1 (2026-10-21)

- `glm5.3-flash` declares its 1,048,576-token context window (was 262,144),
  matching Reka's `/v1/models` on 2026-10-21.
- Setup docs explain the reasoning-effort choice instead of recommending one
  setting, and say to update the plugin regularly.

## 1.0.0 (2026-10-13)

- First release: Reka as a Hermes model provider with five models
  (`qwen3.8-27b`, `glm5.3-flash`, `deepseek4-flash`, `deepseek-v4-pro`,
  `qwen3.6-27b`), their context windows and image input, and reasoning effort
  sent as Reka's `reasoning_effort`.
