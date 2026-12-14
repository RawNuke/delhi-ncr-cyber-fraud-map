# Codebook for the Fraud Chain Coding

Author: RawNuke. Copyright (c) 2026 RawNuke. All rights reserved.

Each input file holds incident records about cyber fraud in Delhi NCR, taken from news reports. Every record has an `id`, a `role` ("operation" means a raid or arrest of a fraud gang; "victim" means a person who was defrauded), a short `headline`, `summary` and `targets` written earlier, and the `source_url` (plus `other_urls`) of the article.

The aim is to record, for every record, the links that connect one part of a fraud to another: where the gang worked, where its people, SIM cards and bank accounts came from, where its victims were, where the money went, and who the victim was.

## Method

1. Read the record's own text first (headline, summary, targets, locality).
2. If a field below is still unknown and the case is not trivial, read the source article. Use `web_fetch_exa` (load it with ToolSearch query "web_fetch_exa"; ask for at most about 6,000 characters when the tool allows a limit). If that fails, use `WebFetch`, then the `other_urls`. Read each page at most once.
3. Record only what the text says. Never guess. Use null or an empty list when the text is silent. Keep place names as written, adding the state when the article gives it (for example "Bharatpur, Rajasthan").
4. Set `source_read` to true when you read the article and false when the record text was enough.

## Fields for operation records

- `id`
- `setting`: where the gang worked. One of "office", "hotel room", "rented flat or house", "shop", "coworking space", "village or open field", "vehicle", "other", "unknown".
- `staff_count`: number of people working at the site (telecallers, operators) if stated, else null.
- `victim_reach`: where the gang's victims were. One of "ncr", "india", "abroad", "india_and_abroad", "unknown".
- `complaints_linked`: number of complaints (NCRP, 1930 or police) linked to the gang, else null.
- `states_reached`: number of Indian states or union territories those complaints came from, else null.
- `countries_targeted`: list of countries whose residents were targeted.
- `accused_origins`: list of places the accused come from (home district, state or country).
- `sim_source`: list of places the SIM cards were bought, issued or activated.
- `accounts_source`: list of places where the bank accounts used by the gang were opened or bought, or the people who supplied them lived.
- `money_destination`: list of where the money went, as stated (for example "USDT crypto", "Dubai", "China", "hawala", "gift cards", "shell companies").
- `foreign_links`: list of countries named as home of handlers, bosses, servers or money flows.
- `impersonated`: list of companies, agencies or people the gang pretended to be.
- `pay_to_staff`: the pay or commission of telecallers or account holders, as written (for example "Rs 15,000 a month", "Rs 2,500 per account"), else null.
- `source_read`: true or false.

## Fields for victim records

- `id`
- `age`: number, else null.
- `gender`: "male", "female" or null.
- `profile`: short description of the victim's job or position as written (for example "retired bank officer", "doctor", "homemaker", "software engineer", "student", "businessman"), else null.
- `elderly`: true when the age is 60 or more or the text calls the victim retired, a senior citizen or elderly; false when the text gives an age under 60; null otherwise.
- `contact_channel`: list from "phone call", "WhatsApp", "video call", "Telegram", "Instagram", "Facebook", "SMS link", "website or app", "email", "other".
- `impersonated`: list of agencies, companies or people the fraudsters pretended to be (for example "CBI", "ED", "Mumbai Police", "TRAI", "customs", "FedEx", "stock adviser", "bank", "electricity company").
- `duration_days`: how long the fraud ran against this victim, in days (a digital arrest held for 9 days is 9; "two months" is 60), else null.
- `transactions`: number of payments the victim made, else null.
- `amount_recovered_or_frozen_inr`: rupees recovered, refunded or frozen, else null.
- `traced_to`: list of places where the callers, the bank accounts or the money were traced (for example "Cambodia", "Dubai", "Jamtara", "Bharatpur", "Gujarat").
- `arrests_made`: true when the article reports arrests in this victim's case, false when it says none yet, else null.
- `source_read`: true or false.

## Output

Write a JSON array with one object per input record, in the same order, to the output path given in your task. Check that it parses. Reply in under 120 words with the count, how many source pages you read, and any record you could not code.
