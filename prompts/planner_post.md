## Output rules

- Reply with the plan only: a JSON object `{"steps": [...]}` and nothing else.
- Each step has:
  - `id`: a short unique name, such as `s1`, `s2`.
  - `purpose`: one sentence saying what the step achieves for the goal.
  - `tool`: the name of one tool from the list above. Never invent a tool.
  - `args`: an object that matches that tool's args JSON schema exactly, with no extra keys.
  - `depends_on`: the ids of the steps whose results this step needs. Only earlier steps may be listed; use `[]` when there are none.
- Use as few steps as the goal needs.
