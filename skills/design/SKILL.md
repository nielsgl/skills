---
name: design
description: Compose a complete screen for an explicitly marked visual ticket, then carry its working reference into the app.
disable-model-invocation: true
---

Set `SKILL_DIR` to the skill directory reported by the host for this invocation. Run this check before reading or changing the project. On failure, return the install message and stop.

```sh
if skill=$(CDPATH= cd -P -- "$SKILL_DIR" && pwd -P); then
    pack=${skill%/skills/design}
    if [ "$pack" != "$skill" ] && [ -x "$pack/scripts/workflow-config" ]; then
        printf '%s\n' "$pack"
        exit 0
    fi
fi
echo 'Install with `<pack>/scripts/install`.' >&2
exit 1
```

Use the visual mark recorded at ticket start. The worker keeps its assigned model. What people see matters as much as the function.

1. Before editing the app, write a short intent. Who looks, at what moment, what should they notice first, second and third, and what must stay undisturbed? Decide the words, empty states and awkward inputs before arranging the screen.
2. Read `docs/agents/design.md` and inspect relevant shipped pictures in `docs/agents/design/` and any linked product guide. Continue with the existing product when the guide is missing or incomplete. Use its sizes, colours, radii, spacing and reusable parts. State a reason for each new value. Use frontend-design for the first design only if the project declares it and it is available.
3. For an ordinary visual ticket, build one free-standing page for the whole affected screen with invented data. When begin returns `visual.large = true`, build three complete options instead. Vary the organizing idea, hierarchy or interaction. A palette swap is insufficient. Keep the content and fixture states equivalent. Keep it outside the product tree. Compose the surroundings too. Render and inspect each option in at least three rounds. In each round record what drew the eye, the weakest relationship and the refinement made or retained. Check the whole screen again after each change.
4. For large work, run the pinned comparison and continue with its chosen page without waiting for owner input. Preserve all three options. Build the production experience from that page's code. Preserve its composition and detail when integrating real controls and data. Do not reimplement a reduced approximation. Verify the function independently.
5. Inspect the built app across the declared light and dark themes, wide and narrow sizes, normal and awkward states. Use only pack-controlled captures with invented data. Never connect to a running installation. Report any check that could fall back to a live target.
6. Request the single picture review. Address each suggestion once or give a reason for declining it. Recheck the integrated result for breakage and functional regressions after changes. Continue engineering review without requesting a second picture critique.
