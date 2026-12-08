# Free edition: your stocks on a website, updated automatically. No Python, no server, no cost.

**What you get:** a website at `https://YOURNAME.github.io/nse-screener/`. GitHub (free) runs your screener by itself:
swing ideas after every market close and intraday ideas about every 15 minutes while NSE is open.
You just open the link (bookmark it on your phone). No login, no button.

**What it uses:** free Yahoo Finance prices (delayed, unofficial). There is no Upstox in this edition.

## One-time setup (about 15 minutes, no programming)

1. **GitHub account.** Go to github.com → Sign up (free).
2. **New repository.** Click the **+** at the top → *New repository* → name it `nse-screener` → choose **Public** (free website hosting needs Public) → *Create repository*.
3. **Upload the files.** Unzip the file you downloaded on your computer. On the new repository page click **uploading an existing file**. Open the unzipped folder and **drag everything inside it** (the `backend` and `free` folders and the files next to them) into the browser page. Wait until all files finish, then click **Commit changes**.
   *If the page says too many files, upload the `backend` folder first, commit, then the `free` folder and the loose files.*
4. **Add the robot's instructions.** Click **Add file → Create new file**. In the name box type exactly `.github/workflows/screener.yml` (typing each `/` makes a folder). Open `WORKFLOW_COPY_PASTE_ME.yml` from the unzipped folder in Notepad, select all, copy, paste it into the big box on GitHub, then **Commit changes**.
5. **Turn on the website.** Repository **Settings → Pages**. Under *Build and deployment → Source* choose **GitHub Actions**.
6. **Run it the first time.** Click the **Actions** tab. If you see a green button saying *I understand my workflows, enable them*, click it. Click **screener** on the left → **Run workflow** → keep *both* → **Run workflow**. Wait 5 to 15 minutes until the run shows a green tick.
7. **Open your site:** `https://YOURNAME.github.io/nse-screener/` (replace YOURNAME with your GitHub username). Done. From now on it updates itself.

## Change your money rules

Open `free/my_settings.json` on GitHub, click the pencil icon, change the numbers (for example `"capital": 15000`, `"max_loss_per_trade": 150`), click **Commit changes**. The next scan uses them. A typo is reported on the website itself instead of breaking anything.
Add market holidays (one date per line) in `free/holidays.txt` the same way.

## What the page tells you honestly

* **DELAYED** means the free data is behind the market: always confirm the price in your broker. **STALE** means it has not updated for over an hour. **OLD** means it is from another day. After 15:30 it says the market is closed and that intraday ideas are not live.
* If Yahoo blocks GitHub's computers on a given day, a red banner says so and the last good results stay visible. Nothing is invented.
* Press **Run a fresh scan now** on the page to open GitHub's Run workflow button (you must be logged in to GitHub).

## Limits (free means trade-offs)

* GitHub can start scheduled runs 5 to 30 minutes late, so intraday ideas can be older than 15 minutes. Do not chase them.
* Your repository is public, so anyone with the link can see your ideas and the capital number you typed. Type any figures you like.
* GitHub pauses scheduled runs after 60 days with no activity in the repository. If the site stops updating, open **Actions → screener → Enable workflow**, or press Run workflow once.
* This edition shows the lists only. The trade journal, paper trading, back-test page and Upstox live data are in the full app (`nse-screener-web.zip`), which needs Python on a computer.
* Intraday ideas use the same signal rules as the full app, but on delayed candles. Swing ideas are long-only.
* Not tested here against real Yahoo (my testing environment cannot reach it); the first run on GitHub is the real test. If it shows a red banner, tell me what it says.
* Research tool. It places no orders and gives no advice. Rank scores are not probabilities.
