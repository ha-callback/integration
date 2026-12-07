package com.example.assistcall.call

import android.annotation.SuppressLint
import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.content.Context
import android.content.Intent
import android.media.AudioAttributes
import android.media.RingtoneManager
import androidx.core.app.NotificationCompat
import androidx.core.app.NotificationManagerCompat
import androidx.core.app.Person
import com.example.assistcall.CallActivity
import com.example.assistcall.R

object Notifications {
    private const val CHANNEL_INCOMING = "incoming_calls"
    private const val CHANNEL_ONGOING = "ongoing_calls"
    const val ID_INCOMING = 1
    const val ID_ONGOING = 2

    fun createChannels(context: Context) {
        val manager = context.getSystemService(NotificationManager::class.java)
        val ringtone = NotificationChannel(
            CHANNEL_INCOMING, context.getString(R.string.channel_incoming), NotificationManager.IMPORTANCE_HIGH,
        ).apply {
            setSound(
                RingtoneManager.getDefaultUri(RingtoneManager.TYPE_RINGTONE),
                AudioAttributes.Builder()
                    .setUsage(AudioAttributes.USAGE_NOTIFICATION_RINGTONE)
                    .setContentType(AudioAttributes.CONTENT_TYPE_SONIFICATION)
                    .build(),
            )
            enableVibration(true)
            vibrationPattern = longArrayOf(0, 800, 800)
            lockscreenVisibility = Notification.VISIBILITY_PUBLIC
        }
        val ongoing = NotificationChannel(
            CHANNEL_ONGOING, context.getString(R.string.channel_ongoing), NotificationManager.IMPORTANCE_LOW,
        )
        manager.createNotificationChannels(listOf(ringtone, ongoing))
    }

    private fun person(caller: String) = Person.Builder().setName(caller).setImportant(true).build()

    private fun callScreen(context: Context, action: String?, requestCode: Int): PendingIntent =
        PendingIntent.getActivity(
            context, requestCode,
            Intent(context, CallActivity::class.java).setAction(action)
                .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_SINGLE_TOP),
            PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT,
        )

    private fun broadcast(context: Context, action: String, requestCode: Int): PendingIntent =
        PendingIntent.getBroadcast(
            context, requestCode,
            Intent(context, CallActionReceiver::class.java).setAction(action),
            PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT,
        )

    /** Ringing: full-screen call UI on the lock screen, heads-up otherwise. */
    @SuppressLint("MissingPermission")
    fun showIncoming(context: Context, caller: String, ringTimeoutMs: Long) {
        val notification = NotificationCompat.Builder(context, CHANNEL_INCOMING)
            .setSmallIcon(R.drawable.ic_call)
            .setContentTitle(caller)
            .setContentText("Incoming call")
            .setCategory(NotificationCompat.CATEGORY_CALL)
            .setPriority(NotificationCompat.PRIORITY_MAX)
            .setVisibility(NotificationCompat.VISIBILITY_PUBLIC)
            .setOngoing(true)
            .setTimeoutAfter(ringTimeoutMs)
            .setFullScreenIntent(callScreen(context, null, 10), true)
            .setStyle(
                NotificationCompat.CallStyle.forIncomingCall(
                    person(caller),
                    broadcast(context, CallActionReceiver.ACTION_DECLINE, 11),
                    // Answer opens the call screen, so the app is in the
                    // foreground when it starts the microphone.
                    callScreen(context, CallActivity.ACTION_ANSWER, 12),
                ),
            )
            .build()
            .apply { flags = flags or Notification.FLAG_INSISTENT } // keep ringing
        if (NotificationManagerCompat.from(context).areNotificationsEnabled()) {
            NotificationManagerCompat.from(context).notify(ID_INCOMING, notification)
        }
    }

    fun cancelIncoming(context: Context) = NotificationManagerCompat.from(context).cancel(ID_INCOMING)

    /** Shown by [CallService] while a call is connected. */
    fun ongoing(context: Context, caller: String): Notification =
        NotificationCompat.Builder(context, CHANNEL_ONGOING)
            .setSmallIcon(R.drawable.ic_call)
            .setContentTitle(caller)
            .setCategory(NotificationCompat.CATEGORY_CALL)
            .setOngoing(true)
            .setContentIntent(callScreen(context, null, 20))
            .setStyle(
                NotificationCompat.CallStyle.forOngoingCall(
                    person(caller), broadcast(context, CallActionReceiver.ACTION_HANG_UP, 21),
                ),
            )
            .build()
}
