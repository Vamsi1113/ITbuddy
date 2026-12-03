---
sop_id: SOP-IT-GDE-001
title: Reset your own company password (self-service password reset)
version: "1.0"
effective_date: 2026-12-01
owner: IT Service Desk
odc: all
department: all
access_groups: []
status: approved
---
# Reset your own company password (self-service password reset)

## Purpose
Employees reset a forgotten or expired company (Microsoft 365) password themselves on Microsoft's official
self-service page, after proving who they are with a registered verification method. No ticket is needed.

## Who can do it yourself
- Anyone whose account has at least one verification method registered (Authenticator app, mobile phone or
  alternate e-mail). Register one first with SOP-IT-GDE-002 if you have none.
- Windows Hello PINs and picture passwords are changed in Settings → Accounts → Sign-in options, not here.

## Before you start
- Have your phone (or the mailbox of your alternate e-mail) with you.
- Close Outlook and Teams when you are done, then sign in again with the new password.
- Never share a password or a verification code with anyone, including IT and Tobi.

## Steps
1. Open the reset page: https://aka.ms/sspr (Tobi can open it for you).
2. **Who are you?** Type your work e-mail address in **Email or Username**, type the characters from the picture if
   asked, then click **Next**.
3. **Verification step 1:** choose **Text my mobile phone**, **Call my mobile phone**, **Email my alternate email**
   or **Approve a notification on my authenticator app**, and follow the prompt.
4. Type the **verification code** you received, then click **Next**. Some accounts ask for a second method.
5. **Choose a new password:** at least 8 characters with letters, a number and a symbol, not one of your last
   passwords. Type it twice and click **Finish**.
6. You see **Your password has been reset**. Press **Win + L** and sign in to this PC with the new password.

## Password rules
- Minimum 8 characters; mix letters, numbers and symbols; no part of your name or user ID.
- Not one of your last 5 passwords. Passwords expire every 90 days.

## What Tobi does
Tobi opens the page, reads it as you go and tells you each next step. It never reads what you type in the boxes and
never asks for your password or codes.

## Call IT when
- The page says **You can't reset your own password** or the feature is not enabled for your account.
- You no longer have any of your registered verification methods (new phone, lost phone).
- Your account is locked after too many attempts and does not unlock within 15 minutes.
