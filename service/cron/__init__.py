from service.cron.inactivityretention import inactivity_retention_forever
from service.cron.betareengagement import send_beta_reengagement_forever
from service.cron.checkphotos import check_photos_forever
from service.cron.entitlements import entitlements_forever
from service.cron.garbagerecords import delete_garbage_records_forever
from service.cron.notifications import send_notifications_forever
from service.cron.nsfwphotorunner import predict_nsfw_photos_forever
from service.cron.pendingdeletion import hard_delete_expired_forever
from service.cron.photocleaner import clean_photos_forever
from service.cron.audiocleaner import clean_audio_forever
from service.cron.verificationjobrunner import verify_forever
from service.cron.profilereporter import report_profiles_forever
from service.cron.fireholbuilder import build_firehol_forever
from service.cron.spotlightretention import spotlight_retention_forever
from service.cron.spotlightcleanup import spotlight_cleanup_forever
from service.cron.emailoutbox import email_outbox_forever
from service.cron.communityweekly import community_weekly_forever
from service.cron.referralintro import referral_intro_forever
from service.cron.leadretention import lead_retention_forever
from service.cron.questionofweek import question_of_week_forever
from service.cron.returnmail import return_mail_forever
from service.cron.pushcomposer import push_composer_forever
from service.cron.waitingnotepush import waiting_note_push_forever
from service.cron.adminalerts import admin_alerts_forever
from service.cron.sendguard import sendguard_forever
from service.cron.supportinbox import support_inbox_forever
import asyncio
from http.server import SimpleHTTPRequestHandler
from socketserver import TCPServer
from database.asyncdatabase import check_connections_forever

class HealthCheckHandler(SimpleHTTPRequestHandler):
    def do_GET(self):
        if self.path == '/health':
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b'Healthy')
        else:
            self.send_response(404)
            self.end_headers()

async def http_server():
    with TCPServer(('0.0.0.0', 8080), HealthCheckHandler) as httpd:
        print("Serving health check on port 8080...", flush=True)
        await asyncio.to_thread(httpd.serve_forever)

async def main():
    await asyncio.gather(
        # Daily: the yearly pause and the 2-year closure of members who
        # stopped using Ahavah (TEC-2534). Off and in dry run by default.
        # It replaces autodeactivate2, the 30-day dormancy job.
        inactivity_retention_forever(),

        # Fetched: 0.1k, returned: 2k
        delete_garbage_records_forever(),

        # Fetched: 0.1k, returned: 100k
        clean_photos_forever(),

        clean_audio_forever(),

        predict_nsfw_photos_forever(),

        # Should only be enabled when it's likely that the object store contains
        # photos which aren't tracked by the DB
        # check_photos_forever(),

        # Fetched: 9k, returned: 70k
        send_notifications_forever(),

        verify_forever(),

        report_profiles_forever(),

        # Phase W: hard-delete pending-deletion person rows past the
        # 7-day grace window. Runs hourly.
        hard_delete_expired_forever(),

        # Re-engagement: beta testers who joined >=7 days ago but still
        # have no waitlist demographics — send the follow-up once. Runs
        # every 6 hours; gated by beta_signup.reengagement_sent_at.
        send_beta_reengagement_forever(),

        # Single writer of the FireHOL binary blocklist the api workers
        # mmap (antiabuse/firehol). Every 4 hours.
        build_firehol_forever(),

        # F10: strips 'premium' from person.entitlements once
        # subscription_expires_at passes. Was dead code (expire_stale had
        # zero callers) until this task. Runs hourly.
        entitlements_forever(),

        # Community Spotlight: enqueues a cleanup job for the artwork of
        # published rows older than RETENTION_DAYS (90). Clears nothing
        # itself. Runs once a day.
        spotlight_retention_forever(),

        # The single drain of the spotlight cleanup job table: the only
        # place a card image is deleted from the object store, and the only
        # place a row's image_key is cleared. Every 10 minutes.
        spotlight_cleanup_forever(),

        # The single drain of the durable email outbox: the only sender of
        # queued mail. It is not the only sender: direct senders still exist
        # (sign-in codes, owner notices, some crons and the manual scripts)
        # and the crons among them are listed in service/cron/send_registry.py.
        # Every email and push, queued or direct, passes smtp/guard.py.
        # Every 30 seconds.
        email_outbox_forever(),

        # e2, the weekly community email. Monday 12:00 UTC, guarded by the
        # week's campaign id so a repeat tick, a restart and an operator
        # pressing Send in the same week all collide on one send. Off
        # unless DUO_CRON_COMMUNITY_WEEKLY_ENABLED=1.
        community_weekly_forever(),

        # The referral intro, a week after a member joins. Guarded by the
        # send log and a per-week outbox id, so repeats and cap skips are
        # safe. Daily. Off with DUO_CRON_REFERRAL_INTRO_ENABLED=0.
        referral_intro_forever(),

        # Leads (TEC-1845): deleted 12 months after their last visit, with
        # any mail still queued for them. Daily.
        lead_retention_forever(),

        # The weekly "Question of the week" post (TEC-1845): next week's,
        # queued once, waiting for artwork and approval. Off unless
        # DUO_CRON_QUESTION_OF_WEEK_ENABLED=1. Daily.
        question_of_week_forever(),

        # The mail held for the owner's proof (health review, Wave 3): likes
        # waiting, reminders, profile views, the one-photo nudge. Every job
        # is behind its own switch, all off by default
        # (service/campaigns/switches.py). Hourly.
        return_mail_forever(),

        # The pushes composed on the Growth tab (TEC-2182): one pass of each
        # due send every 10 minutes. Does nothing unless
        # AHAVAH_PUSH_COMPOSER_ENABLED=1.
        push_composer_forever(),

        # The held pushes of the owner's notes (TEC-2266): one written in a
        # member's quiet hours goes in their morning. Every 10 minutes. Does
        # nothing unless AHAVAH_WAITING_NOTE_PUSH_ENABLED=1.
        waiting_note_push_forever(),

        # Owner alerts (TEC-1897): the daily stale-post email, and the error
        # tally and online days kept to 30 and 120 days. Hourly. Does
        # nothing unless AHAVAH_ADMIN_ALERTS_CRON_ENABLED=1; the email lists
        # posts only with AHAVAH_STALE_POST_ALERT_ENABLED=1 and support
        # messages (TEC-2115) only with AHAVAH_SUPPORT_ALERT_ENABLED=1.
        admin_alerts_forever(),

        # The send guard (send safeguards plan, 2 Nov 2026): moves what
        # smtp/guard.py recorded to Postgres, keeps halts across a Redis
        # restart, alerts the owner and writes the heartbeat the watchdog
        # reads. Every minute.
        sendguard_forever(),

        # The copy of support@ahavah.app in the admin (TEC-2115): reads the
        # support mail Gmail forwards to a Resend receiving address, through
        # Resend's API, read only, and stores each new message. Every 5
        # minutes. Does nothing unless AHAVAH_SUPPORT_INBOX_ENABLED=1 and
        # AHAVAH_SUPPORT_INBOUND_ADDRESS and a Resend key are set.
        support_inbox_forever(),

        check_connections_forever(),

        http_server(),
    )

if __name__ == '__main__':
    asyncio.run(main())
