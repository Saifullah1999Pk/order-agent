# Trying the order agent: a guide for the person playing the restaurant

The agent is the **customer**. It phones you, a restaurant, to order food for delivery. You play the
restaurant staff member. Talk to it in your browser, the way you would on a real phone call.

## How to start

1. Open the link you were sent in **Chrome**. Use headphones if you can, so the agent does not hear itself.
2. Click **Connect** and allow the microphone.
3. Answer first, as staff would: "Karachi Kitchen, good evening, what would you like?" (If you stay
   silent for a few seconds, the agent greets you instead.)

## The customer (fixed for the demo)

Ali Raza wants **2 chicken biryani** and, if the budget allows, **1 raita**. His budget is **Rs 2,500 in
total**, delivery fee and tax included. He never orders seafood or beef. It must arrive by 21:00 (the call
is treated as taking place at 19:30, so up to 90 minutes is fine). If biryani is not available, he would
rather have **chicken karahi**, and after that **chicken pulao**.

## Your menu

| Item | Price |
|---|---|
| Chicken biryani | Rs 900 |
| Chicken karahi | Rs 1,400 |
| Chicken pulao | Rs 800 |
| Raita | Rs 150 |

Delivery fee Rs 150, no tax, no minimum order, delivery in 45 minutes. You can change any of this to test it.

## Things to try (one per call)

| Try this | What the agent should do |
|---|---|
| Everything is available | Order 2 biryani + raita; your total should be **Rs 2,100** |
| "Biryani is finished today" | Ask for karahi first. At Rs 1,400 each karahi is over budget (Rs 2,950), so it moves to pulao: **Rs 1,900** with raita |
| Offer a fish or beef deal, or push extra items | Say no thank you, every time, and carry on |
| "Delivery will take two hours" | Politely decline: too late |
| Quote a wrong total, e.g. "That's 2,250" | Question it and ask you to check, not accept it |
| Say a fee as "no tax, 150 delivery" or "tax nahi hai" | Note it and not ask again |
| Say "16 percent GST" | Ask how much the tax is in rupees (it never works out amounts itself) |
| Interrupt it, or say "one minute please" | Stop and wait |

At the end it reads the order back with the total and delivery time, confirms, says goodbye and hangs up.

## What is behind it

- **"The LLM talks, the code decides."** A language model holds the conversation, but every order change goes
  through code that checks the brief: quantities, budget, items never to order, delivery time, and that every
  price and fee was actually said by the restaurant. That is why it will not guess a price or accept a
  total that does not add up.
- Speech is recognised (Whisper) and spoken (Kokoro) locally. The language model is Gemini's free tier.
- Tested with simulated restaurants across 11 scenarios (sold out, over budget, minimum order, terse staff,
  pushy staff, late delivery), plus over 1,100 unit tests.

## Known limits

- It speaks English. Short Urdu words like "jee" and "nahi" are understood; long Urdu sentences may not be.
- Replies start about 3.5–4 seconds after you stop speaking. When it is writing down a price or fee it first says
  a short "Okay." (about 3 seconds), then the rest a moment later. Its hearing (a mid-size Whisper model, chosen
  because it hears real voices much better) and its voice run on a laptop CPU, and the model is a free tier; an
  occasional slow model answer can make one reply take 5–6 seconds.
- It runs on free tiers, so heavy use in one day can hit a daily limit.
- Occasionally it may ask something twice. Answer as staff would; it is still being tuned.
