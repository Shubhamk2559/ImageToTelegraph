# Image to Telegraph Bot

An owner-only Telegram bot for creating Telegraph pages with guardian-reviewed images and caption links, hosted on ImageKit.

## Deployment

Existing VPS installations can pull the latest commit and restart their service. The existing bot token, owner ID and title are preserved.

A parent or guardian must supervise the ImageKit account and configure its private API key as the server-side environment variable `IMAGEKIT_PRIVATE_KEY`. Never send this key through Telegram or commit it to GitHub.

Publication is disabled for unreviewed content. A guardian must maintain the server-side approved-media list at `/etc/telegraphbot/approved-media.json`, reviewing each image and all associated destination links. A missing or invalid review list causes uploads to be rejected. The bot cannot add approvals.

## Usage

1. Open the bot using /start in a private chat.
2. Check ImageKit configuration using the ImageKit button.
3. Set the page title and select New Page.
4. Submit reviewed images with their reviewed caption links.
5. Select Build Page.

Only permitted, non-explicit images and links may be published. ImageKit access restrictions are respected. Existing ImgBB credentials are no longer used.
