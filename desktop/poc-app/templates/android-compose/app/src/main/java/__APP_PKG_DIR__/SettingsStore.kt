package __APP_ID__

import android.content.Context
import androidx.datastore.preferences.core.Preferences
import androidx.datastore.preferences.core.edit
import androidx.datastore.preferences.core.intPreferencesKey
import androidx.datastore.preferences.core.longPreferencesKey
import androidx.datastore.preferences.core.stringPreferencesKey
import androidx.datastore.preferences.preferencesDataStore
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.flow.map

private val Context.dataStore by preferencesDataStore(name = "settings")

/** Minimum for WorkManager periodic work. */
const val MIN_INTERVAL_MINUTES = 15

data class Settings(
    val url: String = "",
    val intervalMinutes: Int = MIN_INTERVAL_MINUTES,
    val lastPollMillis: Long = 0L,
    val lastPollStatus: String = "",
)

class SettingsStore(context: Context) {
    private val store = context.applicationContext.dataStore

    val settings: Flow<Settings> = store.data.map { it.toSettings() }

    suspend fun current(): Settings = settings.first()

    suspend fun saveConfig(url: String, intervalMinutes: Int) {
        store.edit {
            it[URL] = url.trim()
            it[INTERVAL] = intervalMinutes.coerceAtLeast(MIN_INTERVAL_MINUTES)
        }
    }

    suspend fun recordPoll(status: String) {
        store.edit {
            it[LAST_POLL] = System.currentTimeMillis()
            it[LAST_STATUS] = status
        }
    }

    private fun Preferences.toSettings() = Settings(
        url = this[URL] ?: "",
        intervalMinutes = this[INTERVAL] ?: MIN_INTERVAL_MINUTES,
        lastPollMillis = this[LAST_POLL] ?: 0L,
        lastPollStatus = this[LAST_STATUS] ?: "",
    )

    private companion object {
        val URL = stringPreferencesKey("url")
        val INTERVAL = intPreferencesKey("interval_minutes")
        val LAST_POLL = longPreferencesKey("last_poll_millis")
        val LAST_STATUS = stringPreferencesKey("last_poll_status")
    }
}
