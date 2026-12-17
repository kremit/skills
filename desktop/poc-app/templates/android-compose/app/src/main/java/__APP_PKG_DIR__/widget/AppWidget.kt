package __APP_ID__.widget

import android.content.Context
import androidx.compose.runtime.Composable
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.glance.GlanceId
import androidx.glance.GlanceModifier
import androidx.glance.GlanceTheme
import androidx.glance.action.ActionParameters
import androidx.glance.action.actionStartActivity
import androidx.glance.action.clickable
import androidx.glance.appwidget.GlanceAppWidget
import androidx.glance.appwidget.action.ActionCallback
import androidx.glance.appwidget.action.actionRunCallback
import androidx.glance.appwidget.provideContent
import androidx.glance.background
import androidx.glance.layout.Alignment
import androidx.glance.layout.Column
import androidx.glance.layout.fillMaxSize
import androidx.glance.layout.padding
import androidx.glance.text.FontWeight
import androidx.glance.text.Text
import androidx.glance.text.TextStyle
import __APP_ID__.MainActivity
import __APP_ID__.PollWorker
import __APP_ID__.R
import __APP_ID__.SettingsStore
import java.text.DateFormat
import java.util.Date

/** Home screen widget stub: app name, last poll time, refresh button. */
class AppWidget : GlanceAppWidget() {

    override suspend fun provideGlance(context: Context, id: GlanceId) {
        val settings = SettingsStore(context).current()
        val name = context.getString(R.string.app_name)
        val last = if (settings.lastPollMillis > 0) {
            DateFormat.getTimeInstance(DateFormat.SHORT).format(Date(settings.lastPollMillis))
        } else {
            "never"
        }
        provideContent {
            GlanceTheme {
                WidgetContent(name, last, settings.lastPollStatus)
            }
        }
    }
}

@Composable
private fun WidgetContent(name: String, last: String, status: String) {
    Column(
        modifier = GlanceModifier
            .fillMaxSize()
            .background(GlanceTheme.colors.widgetBackground)
            .padding(12.dp)
            .clickable(actionStartActivity<MainActivity>()),
        verticalAlignment = Alignment.CenterVertically,
        horizontalAlignment = Alignment.Start,
    ) {
        Text(
            text = name,
            style = TextStyle(
                color = GlanceTheme.colors.onSurface,
                fontWeight = FontWeight.Bold,
                fontSize = 16.sp,
            ),
        )
        Text(
            text = "Last poll: $last",
            style = TextStyle(color = GlanceTheme.colors.onSurface, fontSize = 13.sp),
        )
        if (status.isNotBlank()) {
            Text(
                text = status,
                style = TextStyle(color = GlanceTheme.colors.onSurfaceVariant, fontSize = 12.sp),
            )
        }
        Text(
            text = "Refresh",
            modifier = GlanceModifier
                .padding(top = 8.dp)
                .clickable(actionRunCallback<RefreshAction>()),
            style = TextStyle(
                color = GlanceTheme.colors.primary,
                fontWeight = FontWeight.Medium,
                fontSize = 14.sp,
            ),
        )
    }
}

/** Runs one poll now; the worker refreshes the widget when done. */
class RefreshAction : ActionCallback {
    override suspend fun onAction(
        context: Context,
        glanceId: GlanceId,
        parameters: ActionParameters,
    ) {
        PollWorker.pollNow(context)
    }
}
