## What does this change?

<!-- One or two sentences. Link the issue: Fixes #123 -->

## How did you test it?

<!-- The tests you added or ran, and anything you checked by hand (which PC, which tablet). -->

## Checklist

- [ ] I have read the Statspad [Contributor License Agreement](https://github.com/Bkapk/statspad/blob/main/CLA.md) and I agree to it.
- [ ] The suite passes: `python -m unittest discover -s tests -t .`
- [ ] Pages still parse as ES5: `node tools/check_es5.js`
- [ ] No telemetry, no new network listener, secrets only in the keychain (see AGENTS.md).
- [ ] A module that is off still does no work (`tests/test_modules.py`).
- [ ] Docs updated if behaviour changed.