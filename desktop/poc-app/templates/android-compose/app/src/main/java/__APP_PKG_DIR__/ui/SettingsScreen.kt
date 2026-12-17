package __APP_ID__.ui

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.material3.Button
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.unit.dp
import __APP_ID__.MIN_INTERVAL_MINUTES
import __APP_ID__.PollWorker
import __APP_ID__.SettingsStore
import java.text.DateFormat
import java.util.Date
import kotlinx.coroutines.launch

@Composable
fun SettingsScreen(modifier: Modifier = Modifier) {
    val context = LocalContext.current
    val store = remember { SettingsStore(context) }
    val scope = rememberCoroutineScope()

    var url by remember { mutableStateOf("") }
    var interval by remember { mutableStateOf(MIN_INTERVAL_MINUTES.toString()) }
    var lastPoll by remember { mutableStateOf("never") }

    LaunchedEffect(Unit) {
        val s = store.current()
        url = s.url
        interval = s.intervalMinutes.toString()
        if (s.lastPollMillis > 0) {
            lastPoll = "${DateFormat.getDateTimeInstance().format(Date(s.lastPollMillis))} (${s.lastPollStatus})"
        }
    }

    Column(
        modifier = modifier
            .fillMaxSize()
            .padding(16.dp),
        verticalArrangement = Arrangement.spacedBy(12.dp),
    ) {
        Text("Settings", style = MaterialTheme.typography.headlineSmall)
        OutlinedTextField(
            value = url,
            onValueChange = { url = it },
            label = { Text("URL to poll") },
            singleLine = true,
            keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Uri),
            modifier = Modifier.fillMaxWidth(),
        )
        OutlinedTextField(
            value = interval,
            onValueChange = { interval = it.filter(Char::isDigit) },
            label = { Text("Poll interval (minutes, min $MIN_INTERVAL_MINUTES)") },
            singleLine = true,
            keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Number),
            modifier = Modifier.fillMaxWidth(),
        )
        Text("Last poll: $lastPoll", style = MaterialTheme.typography.bodySmall)
        Button(
            onClick = {
                val minutes = (interval.toIntOrNull() ?: MIN_INTERVAL_MINUTES)
                    .coerceAtLeast(MIN_INTERVAL_MINUTES)
                interval = minutes.toString()
                scope.launch {
                    store.saveConfig(url, minutes)
                    if (url.isBlank()) {
                        PollWorker.cancel(context)
                    } else {
                        PollWorker.schedule(context, minutes)
                        PollWorker.pollNow(context)
                    }
                }
            },
        ) {
            Text("Save")
        }
    }
}
