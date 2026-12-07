# Image to Telegraph Bot

Send images with a link in the caption. The bot uploads each image to ImageKit
and builds a Telegraph page: image, its link, next image, its link...

Everything is controlled with buttons. Only the owner can use the bot.

## Deploy on a VPS

```bash
git clone <your-repo-url>
cd <repo-folder>
python3 -m venv venv
source venv/bin/activate
pip install -r requirements.txt
python3 bot.py
```

On the first start the bot asks for the **BOT TOKEN** and **OWNER ID** and
saves them to `config.json` (not uploaded to GitHub). No `.env` needed.

Run it in the background after the first setup:

```bash
nohup python3 bot.py > bot.log 2>&1 &
```

To enter a new token or owner ID later: `python3 bot.py --reset`

## Use

1. Open the bot, send `/start`
2. **API Keys**: add one or more ImageKit private keys (ImageKit Dashboard → Developer options)
3. **Set Title**: the fixed Telegraph title
4. **New Page**: send images, each with its own link in the caption
5. **Build Page**: you get the Telegraph link
