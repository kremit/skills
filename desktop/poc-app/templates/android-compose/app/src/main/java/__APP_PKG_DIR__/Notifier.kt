package __APP_ID__

import android.Manifest
import android.annotation.SuppressLint
import android.app.NotificationChannel
import android.app.NotificationManager
import android.content.Context
import android.content.pm.PackageManager
import android.os.Build
import androidx.core.app.NotificationCompat
import androidx.core.app.NotificationManagerCompat
import androidx.core.content.ContextCompat
import java.util.concurrent.atomic.AtomicInteger

/** Notification helper. Call [init] once (done in PocApp), then [show] from anywhere. */
object Notifier {
    const val CHANNEL_ID = "default"

    private lateinit var appContext: Context
    private val nextId = AtomicInteger(1)

    fun init(context: Context) {
        appContext = context.applicationContext
        val channel = NotificationChannel(
            CHANNEL_ID,
            "General",
            NotificationManager.IMPORTANCE_DEFAULT,
        )
        appContext.getSystemService(NotificationManager::class.java)
            .createNotificationChannel(channel)
    }

    /** True when notifications may be posted. Always true below Android 13. */
    fun hasPermission(context: Context): Boolean =
        Build.VERSION.SDK_INT < Build.VERSION_CODES.TIRAMISU ||
            ContextCompat.checkSelfPermission(
                context,
                Manifest.permission.POST_NOTIFICATIONS,
            ) == PackageManager.PERMISSION_GRANTED

    /** Posts a notification. Silently does nothing without permission. */
    @SuppressLint("MissingPermission")
    fun show(title: String, body: String) {
        if (!hasPermission(appContext)) return
        val notification = NotificationCompat.Builder(appContext, CHANNEL_ID)
            .setSmallIcon(R.drawable.ic_notification)
            .setContentTitle(title)
            .setContentText(body)
            .setStyle(NotificationCompat.BigTextStyle().bigText(body))
            .setAutoCancel(true)
            .build()
        NotificationManagerCompat.from(appContext).notify(nextId.getAndIncrement(), notification)
    }
}
