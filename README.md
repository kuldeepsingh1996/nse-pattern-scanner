# NSE daily setup scanner

Runs on GitHub Actions at 6 PM IST and sends a PDF (stock, CMP, buy above, SL) to Telegram.

## Setup
1. Create a **private** repository and upload everything here, including the hidden `.github` folder.
2. In Telegram, message **@BotFather**, send `/newbot`, and copy the token.
3. Send any message to your new bot, then open `https://api.telegram.org/bot<TOKEN>/getUpdates`
   in your browser and copy the number at `message.chat.id`.
4. In the repo: Settings > Secrets and variables > Actions. Add `TELEGRAM_BOT_TOKEN` and
   `TELEGRAM_CHAT_ID`. Never put the token in a file.
5. Actions tab > **Backtest** > Run workflow (start with 300).
6. Actions tab > **Daily scan** > Run workflow, to test the alert. After that it runs by itself.

If the push step fails, set Settings > Actions > General > Workflow permissions to read and write.

## Know before relying on it
- NSE only. No BSE.
- A pattern marked `untested` or `unproven` has no evidence it makes money.
- Patterns with negative out-of-sample expectancy are dropped once backtested.
- Large/Mid/Small/Micro is based on traded value, not market cap.
- Weekly setups are checked on Fridays only.
- Splits and bonuses are adjusted; demergers and rights issues are not.
- GitHub may start scheduled runs hours late; three triggers reduce, but don't remove, that risk. The first run downloads history and is much slower.
- NSE's terms limit the data to informational, non-commercial use.
