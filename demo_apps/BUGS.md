# Planted bugs in todo_buggy

`todo_buggy` is a copy of `todo_good` with these five changes and nothing else.
Both apps are meant to meet `REQUIREMENTS.md`, and requirement numbers refer to it.
Never give this file to the LLM: it is the answer key for measuring results.

| Bug | Requirement | Steps | Expected | Actual | Cause | Diagnosis |
| --- | --- | --- | --- | --- | --- | --- |
| B1 | 2 | Add a title of only spaces | "Enter a title" is shown | A blank todo is added | `server.py`, `create`: the title is not stripped | `APP_BUG` |
| B2 | 3 | Add a todo with High priority | It is added at the top | The server returns 500 and nothing is added | `server.py`, `SORT_ORDER`: High is missing | `APP_BUG` |
| B3 | 4 | Open the start page | "1 left" | "2 left" | `static/app.js`, `render`: done todos are counted | `APP_BUG` |
| B4 | 6 | Delete a todo, then reload | It stays deleted | It comes back | `server.py`, `delete`: the todo is never removed | `APP_BUG` |
| B5 | 8 | Open the Completed filter | Only done todos | Only todos that are not done | `static/app.js`, `isShown`: the condition is reversed | `APP_BUG` |
