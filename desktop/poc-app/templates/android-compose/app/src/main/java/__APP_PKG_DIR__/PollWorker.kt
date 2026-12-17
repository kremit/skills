package __APP_ID__

import android.content.Context
import android.util.Log
import androidx.work.CoroutineWorker
import androidx.work.ExistingPeriodicWorkPolicy
import androidx.work.OneTimeWorkRequestBuilder
import androidx.work.PeriodicWorkRequestBuilder
import androidx.work.WorkManager
import androidx.work.WorkerParameters
import androidx.glance.appwidget.updateAll
import __APP_ID__.widget.AppWidget
import java.net.HttpURLConnection
import java.net.URL
import java.util.concurrent.TimeUnit
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext

/**
 * Fetches the configured URL and records the result.
 * Android runs periodic work no more often than every 15 minutes, whatever you ask for.
 * For faster polling use a foreground service or push (FCM, ntfy) instead.
 */
class PollWorker(context: Context, params: WorkerParameters) : CoroutineWorker(context, params) {

    override suspend fun doWork(): Result {
        val store = SettingsStore(applicationContext)
        val url = store.current().url
        if (url.isBlank()) return Result.success()

        val status = try {
            withContext(Dispatchers.IO) { fetch(url) }
        } catch (e: Exception) {
            "error: ${e.message}"
        }
        Log.i(TAG, "poll $url -> $status")
        store.recordPoll(status)
        AppWidget().updateAll(applicationContext)

        // Hook: decide here whether the response deserves a notification.
        if (status.startsWith("error")) Notifier.show("Poll failed", status)
        return Result.success()
    }

    private fun fetch(url: String): String {
        val conn = URL(url).openConnection() as HttpURLConnection
        conn.connectTimeout = 10_000
        conn.readTimeout = 10_000
        return try {
            "HTTP ${conn.responseCode}"
        } finally {
            conn.disconnect()
        }
    }

    companion object {
        private const val TAG = "PollWorker"
        private const val UNIQUE_NAME = "poll"

        /** Enqueue (or replace) the periodic poll. */
        fun schedule(context: Context, intervalMinutes: Int) {
            val request = PeriodicWorkRequestBuilder<PollWorker>(
                intervalMinutes.coerceAtLeast(MIN_INTERVAL_MINUTES).toLong(),
                TimeUnit.MINUTES,
            ).build()
            WorkManager.getInstance(context).enqueueUniquePeriodicWork(
                UNIQUE_NAME,
                ExistingPeriodicWorkPolicy.UPDATE,
                request,
            )
        }

        fun cancel(context: Context) {
            WorkManager.getInstance(context).cancelUniqueWork(UNIQUE_NAME)
        }

        /** Run one poll now. */
        fun pollNow(context: Context) {
            WorkManager.getInstance(context)
                .enqueue(OneTimeWorkRequestBuilder<PollWorker>().build())
        }
    }
}
