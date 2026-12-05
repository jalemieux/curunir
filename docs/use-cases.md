# Use cases

What people come to Curunir to do, most common first. Walkthroughs of the web UI use this list, so that every tester judges the same product.

**How it is ordered.** There is no usage data in the repository. The order follows what the product itself puts first: the skills marked `portal_starter` (they appear as starter prompts on an empty chat), then the things every user meets, then the less common. The owner should correct the order where it is wrong (see Open questions).

**How to read an entry.**
- **Who**: the kind of person.
- **Goal**: what they want done.
- **Start**: where they begin, and what they type or tap.
- **Success**: what they can see on screen when it worked.
- **Last verdict**: the result of the latest walkthrough. "Not yet walked" until one is recorded here.

## 1. Ask a question and get a good answer

- **Who**: anyone with an agent set up.
- **Goal**: ask in plain language, get an answer, ask a follow-up.
- **Start**: the chat, an empty or existing conversation. Type a message and send it.
- **Success**: the reply streams in as it is written, with a visible working state while tools run, then a final answer that reads as one piece. The follow-up is answered with the earlier turns in mind.
- **Last verdict**: not yet walked.

## 2. First run: set up the agent

- **Who**: a new owner, on a fresh install.
- **Goal**: get to a working agent that knows who they are.
- **Start**: open the console or portal and send any first message. With no identity file, the agent starts a six-question onboarding (profile, preferences, personality).
- **Success**: the questions are answered in the chat, and the agent afterwards addresses the person by what they said. `/onboarding` redoes it.
- **Last verdict**: not yet walked.

## 3. Research a topic into a report

- **Who**: someone who needs a cited answer to a broad question.
- **Goal**: get a structured report with sources, as a PDF.
- **Start**: a starter prompt or a message such as "Do a deep research pass on passkeys adoption". A vague request makes the agent propose a plan first (`deep-research-guided`).
- **Success**: the chat shows progress, asks to confirm a plan when the request is vague, and ends with the report as a downloadable file.
- **Last verdict**: not yet walked.

## 4. Check a report or a set of claims

- **Who**: someone who got a research report and does not want to trust it blindly.
- **Goal**: an independent audit of the claims.
- **Start**: "Fact-check the report you sent yesterday", in the same or a new conversation.
- **Success**: a list of claims marked supported, unsupported or unverifiable, with sources.
- **Last verdict**: not yet walked.

## 5. Send a file and ask about it

- **Who**: anyone with a document, image or spreadsheet.
- **Goal**: have the agent read it and answer questions about it.
- **Start**: attach with the file picker, drag-and-drop or paste, then type the question. Allowed: PNG, JPEG, GIF, WEBP up to 5 MB, PDF and DOCX up to 10 MB, text formats up to 256 KB, 20 MB per message.
- **Success**: the attachment shows in the message before and after sending, and the answer refers to its contents. A refused file says why.
- **Last verdict**: not yet walked.

## 6. Get a briefing on a schedule

- **Who**: someone who wants news or a status delivered without asking each day.
- **Goal**: a recurring digest, such as AI news every morning at 7.
- **Start**: ask in the chat ("send me a daily AI digest at 7"), or create the schedule on the Schedules panel.
- **Success**: the schedule is listed with its time, can be paused or removed, and the digest arrives at the set time where the person will see it.
- **Last verdict**: not yet walked.

## 7. Analyse a public company or an investment idea

- **Who**: an individual investor or analyst.
- **Goal**: valuation, filings, scenarios, or a written thesis.
- **Start**: "What is Eli Lilly's P/E and how has it moved?", or a request for an investment memo or financial analysis.
- **Success**: figures with their source, tables that stay readable, and for a memo a downloadable document.
- **Last verdict**: not yet walked.

## 8. Ask a tax or a health question

- **Who**: an individual.
- **Goal**: a sourced, careful answer on a US tax treatment, or on a medical or wellness question.
- **Start**: a plain question in the chat.
- **Success**: an answer with sources and the limits of the answer stated.
- **Last verdict**: not yet walked.

## 9. Generate an image

- **Who**: anyone.
- **Goal**: a picture from a description.
- **Start**: "Make an illustration of ...".
- **Success**: the image appears in the reply, can be opened large and downloaded.
- **Last verdict**: not yet walked.

## 10. Find and reuse what the agent made

- **Who**: anyone who asked for a report, a PDF or a file in an earlier session.
- **Goal**: get the file again and download it.
- **Start**: the Files rail on the local console's Chat tab, which lists what the agent wrote to its generated folder, newest first. On the hosted portal a file reaches the person only as a card in the reply; there is no list.
- **Success**: the file downloads. There is no preview, and the list does not say which conversation a file came from.
- **Last verdict**: not yet walked.

## 11. Come back to an earlier conversation

- **Who**: a returning user.
- **Goal**: find a past chat and continue it, or delete it.
- **Start**: the conversation list in the sidebar.
- **Success**: past chats are listed with a title and age, open with their full history, and can be deleted. Chats that arrived while the person was away (a scheduled run, a handoff) are marked unread.
- **Last verdict**: not yet walked.

## 12. See and change what the agent knows

- **Who**: an owner who wants control over what is remembered.
- **Goal**: read what the agent remembers about them, and correct it.
- **Start**: the Memory tab on the local console, a read-only tree of the memory files. Changes are made by telling the agent in chat, or with `/identity`, `/profile`, `/preferences`, `/personality`.
- **Success**: the memory text can be read, a correction made in chat is saved, and the next conversation reflects it. There is no edit-in-place and no Identity panel.
- **Last verdict**: not yet walked.

## 13. Work with more than one agent

- **Who**: an owner who runs several agents in one container (for example finance and scout).
- **Goal**: pick which agent to talk to, and follow a handoff from one to another.
- **Start**: the agent picker, or a "Continue with <agent>" button at the end of a reply.
- **Success**: the chat shows which agent is answering, and a handoff opens the receiving agent's conversation.
- **Last verdict**: not yet walked.

## 14. Stop or redirect the agent mid-answer

- **Who**: anyone whose request is going the wrong way or taking long.
- **Goal**: interrupt, then send a better instruction.
- **Start**: the Stop control while a reply is streaming.
- **Success**: the turn ends promptly, the partial text stays, and the next message is accepted.
- **Last verdict**: not yet walked.

## 15. Talk to it by voice

- **Who**: someone who prefers speaking: hands busy, on a phone, or not typing.
- **Goal**: speak a request, hear the answer, interrupt it.
- **Start**: the Voice button next to the message box on the portal's chat page. It opens the voice screen, `/m/voice`, on the open conversation; opened on its own, the voice screen makes its own conversation.
- **Success**: the person sees their words as captions, hears the reply, can cut it off, and can read the exchange in the chat afterwards.
- **Last verdict**: not yet walked.

## 16. Check on the agent's activity and cost

- **Who**: the owner or operator.
- **Goal**: see what ran, when, and what it cost.
- **Start**: the Usage and Schedules panels.
- **Success**: token and cost figures by day and by agent, and the last run and result of each schedule.
- **Last verdict**: not yet walked.

## 17. Sign in to the hosted portal

- **Who**: a user of the hosted portal (not the local console).
- **Goal**: reach their agent.
- **Start**: the one-time sign-in link sent to them. The portal has no password. The link opens a confirm page showing the email, and confirming starts the session.
- **Success**: the person lands in their conversation. An invalid or rotated link shows an error page with a form to ask for a new one. The portal sends no email, so the request goes to the admin, who sends the link by hand; the form answers the same whether or not the address has an account.
- **Last verdict**: not yet walked.

## Open questions for the owner

1. **Order.** Which use cases do most people come for? The order above is an inference from the starter prompts, not from usage.
2. **Who is the product for?** Several use cases are narrow: investing (7), tax and health (8). Are they core, or examples of what skills can do? A web UX judged against ChatGPT and Claude would put 1, 3, 5, 9 and 10 first.
3. **Local console and hosted portal.** Is use case 17, and the person who signs in, in scope for the redo? Does the redo cover both surfaces, so that use case 10 (files) must work on the portal?
4. **Operator tasks.** Are 12 and 16 meant for every user, or only for the owner who runs the container?
5. **Voice (15).** Voice is the portal's own screen, opened from a Voice button on the chat page. Should it become an overlay inside the chat (it would mean moving the audio code into the shared module)? Must it run locally? The owner said voice is for use on the go, so it belongs on the hosted portal.
6. **Not listed on purpose.** Email, the terminal client and the peer-to-peer handoff between containers are not web UI use cases. The terminal client is being dropped. Say if any of them should be listed.
