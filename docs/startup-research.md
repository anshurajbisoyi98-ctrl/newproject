# Startup research

Checked on 17 December 2026. Anything a company says about itself is marked as its own claim.

## The startup: Bigged

| | |
|---|---|
| What it does | Predicts how a social ad will perform before it runs |
| Funding | $1M pre-seed led by Superset, announced in December 2026; $1.2M in total |
| Founded | 2025 |
| Source | [Bigged's own announcement](https://bigged.com/blog/pre-seed) and [website](https://bigged.com) |

**Problem statement.** Bigged says Meta now finds the audience by itself, so the ad is the biggest thing a brand still controls, yet brands choose ads by gut feel.

**Target audience.** Direct-to-consumer brands and agencies that spend $1M to $100M a year on Meta ads.

**Product.** Its model, Preflight-1, scores a large number of ad variations. Only the two or three predicted to do best are put in the ad account. Bigged says it learned from 1.2 million ads.

**Business model.** Bigged doesn't publish prices. Its site asks brands to book a call, which suggests a sales-led service for large advertisers. That is our reading, not something it states.

## The gap we saw

Bigged helps before an ad runs. It scores ads for big brands and, from what its site describes, doesn't look at what happens after an order is placed.

In India, that is where much of the money is lost. Many shoppers pay cash on delivery (COD), and many of those parcels come back:

- ClickPost reports that 37.51% of COD orders came back in its network, against 5.28% of prepaid orders. This is a vendor's unaudited figure, [quoted by CustomerLabs](https://www.customerlabs.com/blog/how-to-stop-meta-ads-optimizing-on-cod-and-cancelled-orders/).
- The same article says Meta's standard events include no refund or cancellation, so a COD order can count as a full sale even when it comes back.
- A Kae Capital investor told [Inc42](https://inc42.com/features/the-end-of-the-roas-era-in-d2c/) that a campaign with a 3x return can leave about 5% real margin after product cost, discounts and returns.

There is also a timing problem. When the buyer places next week's budget, many of last week's parcels are still on the road.

## What we built instead

| | Bigged | Doorstep ROAS |
|---|---|---|
| Question | Which ad will work? | Which ad set earned money after returns, and how much more can it take? |
| When | Before the ad runs | Before next week's budget is placed |
| Evidence | Past ads and their results | The brand's own orders and delivery status |
| User | Brands spending $1M or more a year | Small Indian agencies and COD brands |
| AI's job | Predict performance | Read the client's rules; code does all the maths |
| Output | Ads to launch | Move this amount now, and let the rest wait until a date |

Nothing was copied from Bigged: no code, design, data or text. The shared idea is the goal of helping Meta advertisers spend with evidence instead of gut feel.

**Our business model.** A weekly memo sold as a service to agencies. The first memo is free, and the price isn't decided. Nobody has paid for it yet, so willingness to pay is still unproven.

## The open-source project: mureo

[mureo](https://github.com/logly/mureo) (Apache-2.0) lets AI assistants manage live Google and Meta ad accounts. We read the code of its budget rebalancing feature to see how an open tool makes this decision:

- It compares each campaign's share of conversions with its share of cost. Above 1.2 counts as efficient and below 0.8 as inefficient.
- It cuts 20% from inefficient campaigns and splits that money among efficient ones.
- It uses results as the ad platform reports them. It doesn't read orders or returns, and doesn't allow for orders still in transit.

Doorstep ROAS covers that missing part. It uses no mureo code.
