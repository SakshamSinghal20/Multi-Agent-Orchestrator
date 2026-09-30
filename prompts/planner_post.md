## Output rules

- Reply with a JSON object `{"summary": "...", "steps": [...]}` and nothing else.
- Keep the summary to one sentence under 140 characters.
- Return 1 to 5 steps. Each step has:
  - `summary`: one sentence under 80 characters saying what the step achieves.
  - `tool`: the name of one tool from the list above. Never invent a tool.
  - `arguments`: an object that matches that tool's args JSON schema exactly, with no extra keys. Values must be nonempty strings.
- Use as few steps as the goal needs.
- Use at most one `inbox.send`, and it must be the final step.
- If the goal is unsupported, return an empty steps list and explain why in the summary.
