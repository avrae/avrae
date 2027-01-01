D&D Beyond Content Integration
==============================

With the release of Avrae 2.0, users can now Link their Discord and D&D Beyond Accounts. Here are some things that you might want to know.

How do I link my D&D Beyond and Discord accounts?
-------------------------------------------------

You can link your accounts on the `Accounts <https://www.dndbeyond.com/account>`_ page on D&D Beyond.

.. note::
    It may take up to 15 minutes for Avrae to recognize the link.

To check the status, use ``!ddb`` to show your D&D Beyond account link.

.. code-block:: text

    !ddb

Linking your accounts gives you the following benefits:

Content Access
--------------
After your accounts are linked, you will be able to access any content you have purchased on D&D Beyond.

.. note::
    If you are in a campaign with content sharing enabled you will also have access to content shared with you.

Private Character Import
------------------------
Linking your D&D Beyond and Discord accounts lets Avrae import your characters from D&D Beyond without having to
make the character sheet public.

Dice Sync
---------
If your DM links your D&D Beyond campaign with a Discord channel using the ``!campaign`` command, any dice you roll
on your character sheet or in the D&D Beyond Player App will show up in Discord in real time!

Also, any checks, saves, or attacks you roll in the linked Discord channel will appear on your character sheet and
the Player App in real time!


Where can I go if I have issues or Questions?
----------------------------------------------
The `Avrae Development Discord <https://support.avrae.io>`_ is a great place to ask questions and get help where
you need it. Come join us!

Optional Game Log event subscriptions
-------------------------------------

For deployments whose operators have approved an external application, a campaign DM
may opt into forwarding structured, campaign-visible D&D Beyond dice events. This
feature is off by default. It does not expose Redis, require a user's D&D Beyond
credentials, or replace Discord dice synchronization.

In the linked Discord channel, use:

.. code-block:: text

    !campaign events CAMPAIGN_ID status
    !campaign events CAMPAIGN_ID APPLICATION_ID
    !campaign events CAMPAIGN_ID off

The current D&D Beyond DM must confirm sharing with a registered application. DMs
should inform their players before enabling this feature. Unlinking or relinking
a campaign removes the subscription. Disabling it also invalidates queued
deliveries; requests already in flight cannot be recalled.

Operators
~~~~~~~~~

Set the optional environment variable ``AVRAE_GAMELOG_SUBSCRIBERS`` to a JSON
object mapping application IDs to fixed HTTPS endpoints and unique 32-byte
secrets expressed as 64 hexadecimal characters. For example, the shape is:

.. code-block:: json

    {"tracker": {"url": "https://receiver.example.com/events", "secret": "REPLACE_WITH_64_HEX_CHARACTERS"}}

The example secret is intentionally invalid. Generate a random secret separately
for every application. Keep these in deployment secrets, never in commands or logs.
Register only explicitly approved receivers, and enforce egress controls and
trusted DNS to prevent access to internal addresses. The feature must be reviewed
against applicable data-sharing policies before production enablement. DMs cannot
supply arbitrary destination URLs or secrets.

Receiver contract
~~~~~~~~~~~~~~~~~

The version 1 JSON receipt includes event ID, campaign ID, linked guild/channel
IDs, mapped Discord user ID, entity ID/type, action, original timestamp, roll ID,
dice notation, original face values, roll types, modifiers and totals. It may
include the actor name only when the source entity matches the dice context.
It excludes D&D Beyond account IDs, avatar URLs, user-scoped/private events,
credentials, other event types, and Avrae-originated echoes. Existing account
linking and campaign channel requirements apply.

Verify ``X-Avrae-Event-Signature`` (hexadecimal SHA-256 HMAC with prefix
``sha256=``) using the shared key and exact request bytes. The signed input is the
ASCII ``X-Avrae-Event-Timestamp`` header, a period, and the unmodified body.
Compare signatures in constant time, enforce a short timestamp window, and
deduplicate by campaign ID and event ID. Validate the application and current
subscription ID, and authorize the campaign before applying any results.

Delivery is best-effort, bounded, and asynchronous, with a three-second HTTP
timeout, no redirects, no retries, and no history replay. Missing or unsupported
events can occur; consumers should retain their ordinary reconciliation and
polling mechanisms. A receipt is evidence of dice results, not authorization
to apply damage or execute a game action.
