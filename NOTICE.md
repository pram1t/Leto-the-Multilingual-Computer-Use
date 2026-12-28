# Third-party code

- **OpenSkydive** by deongdion (https://github.com/deongdion/OpenSkydive, commit 26acf45), MIT.
  `leto/vendor/skydive/windows_input.py` and `keys.py` are copied with changed imports; `support.py`
  is condensed from it. `leto/agent.py` follows its design of running tool calls while the reply is
  still streaming. License: `leto/vendor/skydive/LICENSE`.
- **OpenDive** by its contributors (https://github.com/okyssta/opendive, commit 0685d1e), MIT.
  The 0..1000 coordinate convention and the idea of classifying actions by risk come from it.
  License: `leto/vendor/skydive/LICENSE.opendive`.

Neither project is affiliated with this one, with Sarvam, or with OpenAI.
