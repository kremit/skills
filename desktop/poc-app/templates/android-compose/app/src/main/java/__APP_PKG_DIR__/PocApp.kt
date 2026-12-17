package __APP_ID__

import android.app.Application

class PocApp : Application() {
    override fun onCreate() {
        super.onCreate()
        Notifier.init(this)
    }
}
