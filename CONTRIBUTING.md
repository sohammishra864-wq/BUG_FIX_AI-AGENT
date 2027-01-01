# Contributing

Thanks for wanting to help. This project is small, so the process is too.

## Before you start

- For anything larger than a typo, open an issue first or comment on an existing one, and say
  what you plan to do. Wait for a maintainer to agree before writing a large change.
- One concern per pull request. No drive-by reformatting.

## Set up and test

```bash
python -m venv .venv && source .venv/bin/activate    # Windows: .venv\Scripts\activate
pip install pytest markdown-it-py -r github-bug-agent/mcp_server/requirements.txt -r github-bug-agent/adk_agent/requirements.txt

python -m pytest github-bug-agent/mcp_server
python -m pytest github-bug-agent/adk_agent
python -m pytest github-bug-agent/eval
```

The tests run offline. Add or update a test for any change in behaviour. CI also builds both
containers and runs the Action's queue mode, so a pull request must keep those working.

To run the services, see "Standalone agents" in the README.

## What a good change looks like here

- It keeps the agents read-only by default and leaves every post to a human's approval.
- Anything that turns model output into a GitHub post goes through `postprocess.sanitize`. If you
  find a way to get a live link, image, mention or HTML tag past it, add the input to `ATTACKS` in
  `adk_agent/test_postprocess.py` and fix it.
- It does not add a dependency for something a few lines can do.
- A change to a prompt or a tool says what it is meant to improve, and how you checked. If you
  can run the eval in `github-bug-agent/eval/`, include the before and after numbers.

## AI-assisted contributions

You may use AI tools. You are responsible for every line you submit.

- **Understand it.** Be able to explain what your change does and why, without the tool.
- **Test it.** Run the tests yourself. Do not submit code that has not been run.
- **Say so.** Note in the pull request which tool helped and with what. There is no penalty.
- **Write to us yourself.** Issue text, pull request descriptions and replies to review must be
  in your own words. Pasted model output will be closed.
- **No unattended agents.** Do not point an agent at this repository to open issues, comments or
  pull requests without a person reviewing each one first.

Pull requests that look generated and unreviewed will be closed without a detailed review.

## Security

Please do not open a public issue for a vulnerability. Use GitHub's "Report a vulnerability"
button on the repository's Security tab.
