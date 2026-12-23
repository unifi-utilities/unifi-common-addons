# AGENTS.md

Guidance for AI agents (and the people steering them) contributing to this repository. Read this before opening an issue or pull request. Human contributors are welcome to follow it too.

## What this project is

`unifi-common-addons` is a collection of independent addons for UniFi OS 4.x gateways. Each addon lives in its own folder and runs at boot through [unifi-common](https://github.com/unifi-utilities/unifi-common), which runs the scripts in `/data/on_boot.d`.

Most users are home network owners following an addon's README over SSH. They are not shell experts. Many of these addons sit on the path to the internet (WAN authentication, IPv6, PPPoE, routing), so a broken addon can take the whole household offline, including the remote access the user would need to fix it. Judge every change from their point of view.

## Scope

**In scope:**

- Fixes and improvements to existing addons
- New addons that extend a UniFi OS gateway and run through `/data/on_boot.d`, agreed on in an issue first
- Tests and CI for addons

**Out of scope:**

- Changes to the boot mechanism itself. That belongs in [unifi-common](https://github.com/unifi-utilities/unifi-common).
- Support for UniFi OS before 4.x
- Changes that modify UniFi's own configuration in ways the controller doesn't expect, beyond what the addon already documents

If you are unsure whether something is in scope, open an issue and ask before writing code.

## Rules for pull requests

1. **One addon, one change per PR.** One bug fix or one feature in one addon. Don't touch several addons in one PR, even for the same kind of fix. Large PRs will be sent back to be split, not reviewed.
2. **Keep it small.** Prefer the smallest change that fixes the problem. Do not refactor, rename, reformat, or "modernize" code you didn't need to touch.
3. **No new tools, languages, or dependencies without asking first.** Don't add runtimes, packages, linters, or package manifests without an issue where a maintainer has agreed.
4. **No style-only churn.** Do not mix formatting changes into behavior changes.
5. **Don't change user-facing behavior silently.** If a change makes a previously working setup stop, behave differently, or need new steps, say so plainly in the PR description and in the addon's README.
6. **Link an issue.** Reference the issue the PR fixes (`Fixes #123`). A new addon always needs an agreed issue first.
7. **Use conventional commit titles** with the addon as the scope, such as `fix(ra-deprecate): ...`, `feat(pppoe-reconnect): ...`, `test(hdhomerun-discovery): ...`, `docs(nspawn-container): ...`, `ci: ...`.
8. **Don't add a CHANGELOG or bump a version.** Maintainers publish releases with the Release workflow, and release notes are generated from PR titles (`.github/release.yml`), so write a clear PR title.

## Addon layout

Existing addons keep the paths their users already have. Don't move them. New addons follow the layout of recent ones such as `hdhomerun-discovery`, `pppoe-reconnect`, and `ra-deprecate`:

- Everything for the addon lives in its own top-level folder, named after the addon.
- On the gateway it installs to `/data/unifi-common-addons/<addon>/`.
- Its boot entry is `/data/on_boot.d/NN-<addon>.sh`. Pick a number that fits its place in the boot order and doesn't clash with the other addons.
- It has a `README.md` covering what it does, what's needed, setup, how to check it works, what to do when something goes wrong, updating, what happens after a firmware update, and removal. Its download commands use the latest release, not `main`.
- It has a `tests/` folder that runs off the gateway.
- It is added to the list in the top-level `README.md`.

## Writing the scripts

- Match the shebang of the file you are editing. New scripts and boot entries should be POSIX `sh`. unifi-common sources a non-executable `.sh` boot entry with `sh`, so those must be POSIX `sh` whatever their shebang.
- Use only what ships on UniFi OS. Don't `apt install` into the firmware root: firmware updates wipe it. If an addon really needs a package, keep it under `/data` and get agreement first.
- Let tests point the script at a temporary root, config, or stub through environment variables (see `pppoe-reconnect` and `hdhomerun-discovery`), and keep the real paths as the defaults.
- Use 2-space indentation in new files, and match the existing indentation in files you edit.
- Scripts must pass `shellcheck -S warning` with no new warnings.

## Safety rules

These scripts run as root on the device that connects the user to the internet.

- **Fail closed.** If a lookup, download, check, or write fails, stop with a clear error. Never fall back to a guessed value or carry on after a failed step.
- **Don't break the connection.** Check and prepare everything you can before touching interfaces, routes, firewall rules, or WAN authentication. If you must take something down, bring it back on failure.
- **Boot entries must be idempotent and quick.** They run on every boot and may run more than once. They must not block boot, wait on the network without a timeout, or fail the boot when the addon is misconfigured.
- **Survive firmware updates.** `/data` persists; `/etc`, `/usr`, and systemd units outside `/data` don't. Recreate what's needed from `/data` at boot.
- **Don't touch files you didn't create.** Use private temp directories, don't overwrite UniFi's files or other addons' files, and make `uninstall` remove only what the addon installed.
- **Keep secrets out of logs and the repo.** Never print or commit certificates, private keys, serial numbers, MAC addresses, passwords, or a user's real IPs or prefixes. Mask them in test fixtures and in logs you paste into issues or PRs.
- **Keep `--force` meaningful.** Don't add new ways to bypass safety checks without maintainer agreement.

## Output for users

- Messages should say what happened and what to do next, in plain words.
- Any command the script prints for users to copy must work when pasted as-is: quote paths and values.
- Keep output short. Don't add banners, emoji, promotional links, or extra links without maintainer agreement.

## Tests

- Each addon with tests runs them from its own folder, for example:
  ```bash
  cd hdhomerun-discovery && sh tests/run.sh
  ```
- Tests run off the gateway, with stubs for `systemctl`, `ip`, and similar tools, against a temporary root. They must never touch the real system paths of the machine running them.
- Add or update a test for any behavior you change. Test the production script, not a copy.
- Don't change existing assertions to make them pass. If a test fails, fix the code or explain in the PR why the expected behavior changed.
- Some addons have a workflow in `.github/workflows/` that runs their tests and ShellCheck on PRs. A new addon with tests may add one in the same shape (path filters for its own folder, `permissions: {}`, actions pinned to a commit SHA, a `workflow_call` trigger, and a job in `release.yml` that calls it). Say so in the issue.

## Being honest about testing

- Off-box tests are not gateway tests. Never claim a gateway model or firmware works if you didn't run the addon on it.
- In the PR description, say exactly what you ran: which tests, ShellCheck, and the gateway model, UniFi OS version, and ISP setup you tested on, and what you didn't.
- Say whether you rebooted the gateway and whether you tested after a firmware update, if your change affects either.
- If CI hasn't run yet (fork workflows need maintainer approval), say so rather than reporting it as passing.

## AI disclosure

- Tick the AI box in the PR template and say which tool you used and how.
- Say what a human actually checked: what was read, what was run, and what was not.
- Non-maintainers may have only one AI-assisted PR open at a time.
- An agent must not approve or merge its own PR.

## Before you open a PR

- [ ] It's in scope, and it's one change to one addon
- [ ] There's an agreed issue, and the PR links it
- [ ] No new tools, languages, or dependencies, unless agreed
- [ ] Tests added or updated, and the addon's tests pass
- [ ] ShellCheck passes
- [ ] No secrets, serials, MACs, or real addresses in code, fixtures, or logs
- [ ] The addon's README is updated if users will notice the change
- [ ] The PR description says what changed, why, how it was tested, and how AI was used
