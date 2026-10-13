## Output rules

- Reply with the plan only: a JSON object `{"summary": "...", "steps": [...]}` and nothing else.
- `summary`: one sentence under 140 characters describing the plan.
- Return 1 to 8 steps. Each step has:
  - `id`: a short unique name, such as `s1`, `s2`.
  - `purpose`: one sentence under 80 characters saying what the step achieves for the goal.
  - `tool`: the name of one tool from the list above. Never invent a tool.
  - `args`: an object that matches that tool's args JSON schema exactly, with no extra keys.
  - `depends_on`: the ids of the steps whose results this step needs. Only earlier steps may be listed; use `[]` when there are none.
- Use as few steps as the goal needs.
- A tool that needs operator approval may be used at most once, and only as the final step.
- If the goal can't be done with the listed tools, return an empty `steps` list and explain why in `summary`.
