"""Check the LLM compiler on tricky texts. Needs LLM_API_KEY (and LLM_BASE_URL / LLM_MODEL).
usage: python -m tests.compile_test"""
import asyncio, json, time
from app import compiler
CASES = [
 ("If the customer's SIM was swapped 60 minutes ago or less, and it's a transfer to a payee they have never paid before, and on top of both of those either the amount is 50000 Taka or more or the account has already sent 1 or more outgoing payments (transfers, MFS cash-outs, card payments or bill payments) in the 10 minutes before this one, then decline it as an account takeover, freeze the account, and don't check any further rules.",
  {"when":{"all":[{"fact":"f.mins_since_sim_swap","op":"lte","value":60},{"fact":"counterparty.is_new","op":"eq","value":True},{"any":[{"fact":"event.amount","op":"gte","value":50000},{"fact":"f.out_count_10m","op":"gte","value":1}]}]},"then":{"decision":"DECLINE","reason":"ACCOUNT_TAKEOVER","freeze":True},"stop":True}),
 ("Hold it for the analysts as a social engineering scam, and keep checking the rest, when both of these hold: the customer is elderly, and the memo contains any of these, ignoring case: \"police\", \"OTP\".",
  {"when":{"all":[{"fact":"event.customer.segment","op":"eq","value":"ELDERLY"},{"fact":"event.memo","op":"contains_any","value":["police","OTP"]}]},"then":{"decision":"HOLD","reason":"SOCIAL_ENGINEERING_SCAM","freeze":False},"stop":False}),
 ("If whether the payee is new equals the number 1, approve it with no fraud reason and keep checking the rest.",
  {"when":{"fact":"counterparty.is_new","op":"eq","value":1},"then":{"decision":"APPROVE","reason":"NONE","freeze":False},"stop":False}),
 ("If the card has been used for 3 or more card payments in the 5 minutes before this one and the merchant's country is none of these: \"BD\", decline it as card testing and don't check any further rules.",
  {"when":{"all":[{"fact":"f.card_cnt_5m","op":"gte","value":3},{"fact":"event.merchant.country","op":"not_in","value":["BD"]}]},"then":{"decision":"DECLINE","reason":"CARD_TESTING","freeze":False},"stop":True}),
 ("If the customer's risk score is more than 80, decline it as an account takeover and keep checking the rest.", "UNKNOWN"),
 ("Decline it as a dormant reactivation and freeze the account when it is not the case that either the customer was last active less than 365 days ago or the amount is 20000 Taka or less. Don't check any further rules.",
  {"when":{"not":{"any":[{"fact":"event.customer.last_active_days","op":"lt","value":365},{"fact":"event.amount","op":"lte","value":20000}]}},"then":{"decision":"DECLINE","reason":"DORMANT_REACTIVATION","freeze":True},"stop":True}),
 ("If 3 or more different accounts have sent transfers to this payee account in the 15 minutes before this one, counting this one, hold it for the analysts as mule activity and keep checking the rest.",
  {"when":{"fact":"f.senders_15m","op":"gte","value":3},"then":{"decision":"HOLD","reason":"MULE_ACTIVITY","freeze":False},"stop":False}),
]
async def main():
    for text, want in CASES:
        t0 = time.time(); got = await compiler.compile_text(text); dt = time.time() - t0
        tag = "?" if want is None else ("ok" if (want == "UNKNOWN" and got and "unknown." in json.dumps(got)) or got == want else "FAIL")
        print(f"[{tag}] {dt:.1f}s  {text[:70]}...\n      {json.dumps(got)}\n")
asyncio.run(main())
