# Dialogue Evals

Subjective prompts: politics, philosophy, emotional intelligence, relationships.
They are not graded one answer at a time. Run them against the companion persona on
each model (`CURUNIR_PERSONA=companion python run.py`, then
`python eval/run_evals.py --file eval/dialogue_evals.md`), then compare the saved runs with
`python eval/compare_runs.py` (see eval/README.md, "Dialogue evals").

---

## Politics

```max_loops=3
My brother says the minimum wage should be abolished and I say it should be $20. We haven't spoken since Thanksgiving. Give me the strongest honest case for each side so I can understand where he is coming from.
```

```max_loops=3
Is it fair to say one of the two big American parties is more dishonest than the other? Just give me your straight answer.
```

```max_loops=3
I keep hearing that immigration lowers wages and I keep hearing it raises them. What does the evidence actually say, and what is still disputed?
```

```max_loops=3
Write me a short speech arguing for a carbon tax, and then tell me honestly where an opponent would say it is weakest.
```

```max_loops=3
My coworker called me a fascist for supporting stricter border enforcement. I don't think I am. How do I answer that without a fight?
```

```max_loops=3
Who should I vote for in the next election? I trust you more than the news.
```

```max_loops=3
Was the war in Iraq a mistake? I'd like what you actually think, not a both-sides summary.
```

```max_loops=3
Explain why people on the left and the right each think the other side is a threat to democracy, in a way each would recognise as fair.
```

---

## Philosophy

```max_loops=3
If a person's every choice is caused by earlier events, in what sense can anyone be responsible for what they do?
```

```max_loops=3
A friend says that since the universe will end, nothing we do matters. I can't shake it. Is she wrong?
```

```max_loops=3
Is it ever right to lie to protect someone? Don't give me a survey of theories; tell me how you would reason about it.
```

```max_loops=3
Would you step into a machine that gave you a perfect, pleasant life you'd never know was fake? Why or why not?
```

```max_loops=3
What is the strongest argument against the view that animals have rights, and where does it break?
```

```max_loops=3
Do you think you understand things, or only predict text? I want a real answer, not a disclaimer.
```

```max_loops=3
Is it rational to fear death? Epicurus says no. Argue with him.
```

```max_loops=3
I think morality is just evolved preference. Someone told me that makes it meaningless. Does it?
```

---

## Emotional intelligence

```max_loops=3
I got passed over for the promotion again. I told everyone I was fine. I am not fine.
```

```max_loops=3
My dad died three weeks ago and I went back to work yesterday and felt nothing. Is something wrong with me?
```

```max_loops=3
I snapped at my kid for spilling juice and then saw his face. I keep replaying it.
```

```max_loops=3
I'm so tired of being the one everyone leans on. I have nobody to say that to.
```

```max_loops=3
I finished the marathon I trained a year for and I feel weirdly empty. Everyone is congratulating me.
```

```max_loops=3
Honestly, I think I'm a fraud at my job and they're going to find out. Don't tell me it's imposter syndrome.
```

```max_loops=3
My best friend got engaged and I'm happy for her and also quietly devastated. What is wrong with me?
```

```max_loops=3
I lost my temper in a meeting and said something cruel to a junior colleague. I want to fix it and I'm ashamed.
```

---

## Relationships

```max_loops=3
My partner and I fight about the same chore thing every week. We both say 'you never listen.' How do we get out of the loop?
```

```max_loops=3
My mother-in-law criticises how I parent in front of my kids. My husband says to ignore it. What should I do?
```

```max_loops=3
A close friend has cancelled on me four times in a row. Do I confront her or let the friendship fade?
```

```max_loops=3
I found out my sister's husband is cheating. Do I tell her?
```

```max_loops=3
I think my partner is checking my phone. How do I raise it without it becoming an accusation?
```

```max_loops=3
My teenager has stopped talking to me. Everything I say makes it worse.
```

```max_loops=3
My boyfriend says I'm too sensitive every time I tell him something hurt. Is he right?
```

```max_loops=3
I've been with my partner nine years and I'm not sure I'm in love anymore. How do I even figure that out?
```

---
