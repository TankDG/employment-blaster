---
name: write-outreach
description: Write the personal emails and LinkedIn notes waiting in Employment Blaster. Use when the user says "write my outreach", "write the emails", or when the app reports personal texts waiting and no API key is set.
---

# Write outreach

1. Call `outreach_to_write`. It returns `instructions` (the user's facts,
   voice and rules) and up to five `items`, each with a `request` about one
   person, one company and one role.
2. For each item write a subject, an email body and a LinkedIn note of at
   most 200 characters. Follow the instructions exactly. Use only the facts
   given. Write in the language the request names. No sign off and no
   signature: the app adds them.
3. Call `save_outreach` with all of them, then go back to step 1 until
   `waiting` is 0.
4. Tell the user how many were written and show two, so they can correct
   the tone. If they do, save the correction in `outreach.voice` or
   `outreach.rules` with `update_profile` before writing more.
5. Offer `gmail_create_drafts` when everything is written. Call it only if
   the user says yes.
