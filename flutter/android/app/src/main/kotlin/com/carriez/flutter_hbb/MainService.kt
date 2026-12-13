package com.carriez.flutter_hbb

import ffi.FFI

/**
 * Capture screen,get video and audio,send to rust.
 * Dispatch notifications
 *
 * Inspired by [droidVNC-NG] https://github.com/bk138/droidVNC-NG
 */

import android.Manifest
import android.annotation.SuppressLint
import android.app.*
import android.app.PendingIntent.FLAG_IMMUTABLE
import android.app.PendingIntent.FLAG_UPDATE_CURRENT
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.content.pm.ServiceInfo
import android.content.res.Configuration
import android.content.res.Configuration.ORIENTATION_LANDSCAPE
import android.graphics.Color
import android.graphics.PixelFormat
import android.hardware.display.DisplayManager.VIRTUAL_DISPLAY_FLAG_AUTO_MIRROR
import android.hardware.display.VirtualDisplay
import android.media.*
import android.media.projection.MediaProjection
import android.media.projection.MediaProjectionManager
import android.os.*
import android.util.DisplayMetrics
import android.util.Log
import android.view.Surface
import android.view.Surface.FRAME_RATE_COMPATIBILITY_DEFAULT
import android.view.WindowManager
import androidx.annotation.Keep
import androidx.annotation.RequiresApi
import androidx.core.app.ActivityCompat
import androidx.core.app.NotificationCompat
import androidx.core.content.ContextCompat
import io.flutter.embedding.android.FlutterActivity
import java.util.Collections
import java.util.concurrent.Executors
import kotlin.concurrent.thread
import org.json.JSONException
import org.json.JSONObject
import java.nio.ByteBuffer
import kotlin.math.max
import kotlin.math.min

const val DEFAULT_NOTIFY_TITLE = "RigDesk"
const val DEFAULT_NOTIFY_TEXT = "Service is running"
const val DEFAULT_NOTIFY_ID = 1
const val SERVICE_GROUP = "rig-service"
const val NOTIFY_ID_OFFSET = 100

const val MIME_TYPE = MediaFormat.MIMETYPE_VIDEO_VP9

// video const

const val MAX_SCREEN_SIZE = 1200

const val VIDEO_KEY_BIT_RATE = 1024_000
const val VIDEO_KEY_FRAME_RATE = 30

class MainService : Service() {

    @Keep
    @RequiresApi(Build.VERSION_CODES.N)
    fun rustPointerInput(kind: Int, mask: Int, x: Int, y: Int) {
        // turn on screen with LEFT_DOWN when screen off
        if (!powerManager.isInteractive && (kind == 0 || mask == LEFT_DOWN)) {
            if (wakeLock.isHeld) {
                Log.d(logTag, "Turn on Screen, WakeLock release")
                wakeLock.release()
            }
            Log.d(logTag,"Turn on Screen")
            wakeLock.acquire(5000)
        } else {
            when (kind) {
                0 -> { // touch
                    InputService.ctx?.onTouchInput(mask, x, y)
                }
                1 -> { // mouse
                    InputService.ctx?.onMouseInput(mask, x, y)
                }
                else -> {
                }
            }
        }
    }

    @Keep
    @RequiresApi(Build.VERSION_CODES.N)
    fun rustSwipe(x1: Int, y1: Int, x2: Int, y2: Int, durationMs: Int, hold: Boolean) {
        val service = InputService.ctx ?: return
        if (!powerManager.isInteractive || Build.VERSION.SDK_INT < Build.VERSION_CODES.O) return
        val screen = SCREEN_INFO
        if (x1 !in 0 until screen.width || x2 !in 0 until screen.width ||
            y1 !in 0 until screen.height || y2 !in 0 until screen.height ||
            durationMs !in 1..5000) return
        InputService.lastInjectedMs = android.os.SystemClock.uptimeMillis()
        val scale = screen.scale
        service.timedSwipe(x1 * scale, y1 * scale, x2 * scale, y2 * scale, durationMs.toLong(), hold)
    }

    @Keep
    @RequiresApi(Build.VERSION_CODES.N)
    fun rustKeyEventInput(input: ByteArray) {
        InputService.ctx?.onKeyEvent(input)
    }

    @Keep
    fun rustGetByName(name: String): String {
        return when (name) {
            "timed_swipe" -> (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O).toString()
            "screen_size" -> {
                JSONObject().apply {
                    put("width",SCREEN_INFO.width)
                    put("height",SCREEN_INFO.height)
                    put("scale",SCREEN_INFO.scale)
                }.toString()
            }
            "is_start" -> {
                isStart.toString()
            }
            "is_ready" -> {
                isReady.toString()
            }
            else -> ""
        }
    }

    @Keep
    fun rustSetByName(name: String, arg1: String, arg2: String) {
        when (name) {
            "add_connection" -> {
                try {
                    val jsonObject = JSONObject(arg1)
                    val id = jsonObject["id"] as Int
                    val username = jsonObject["name"] as String
                    val peerId = jsonObject["peer_id"] as String
                    val authorized = jsonObject["authorized"] as Boolean
                    val isFileTransfer = jsonObject["is_file_transfer"] as Boolean
                    val type = if (isFileTransfer) {
                        translate("Transfer file")
                    } else {
                        translate("Share screen")
                    }
                    if (authorized) {
                        val capturing = isFileTransfer || startCapture()
                        val seesScreen = !isFileTransfer &&
                            !jsonObject.optBoolean("is_terminal") &&
                            !jsonObject.optBoolean("is_view_camera") &&
                            jsonObject.optString("port_forward").isEmpty()
                        val rigJoined = jsonObject.optString("rig_joined")
                        if (rigJoined.isNotEmpty()) {
                            rigJoinedNotification(id, rigJoined, jsonObject.optString("rig_joined_said"))
                        } else if (capturing || !seesScreen) {
                            onClientAuthorizedNotification(id, type, username, peerId)
                        } else {
                            noPictureNotification(id, username)
                        }
                    } else {
                        loginRequestNotification(id, type, username, peerId)
                    }
                } catch (e: JSONException) {
                    e.printStackTrace()
                }
            }
            "remove_connection" -> {
                val id = arg1.toIntOrNull() ?: return
                if (noPicture.remove(id) || rigRequests.contains(id)) {
                    cancelNotification(id)
                }
                loginPromptDone(id)
            }
            "update_voice_call_state" -> {
                try {
                    val jsonObject = JSONObject(arg1)
                    val id = jsonObject["id"] as Int
                    val username = jsonObject["name"] as String
                    val peerId = jsonObject["peer_id"] as String
                    val inVoiceCall = jsonObject["in_voice_call"] as Boolean
                    val incomingVoiceCall = jsonObject["incoming_voice_call"] as Boolean
                    if (!inVoiceCall) {
                        if (incomingVoiceCall) {
                            voiceCallRequestNotification(id, "Voice Call Request", username, peerId)
                        } else {
                            if (!switchOutVoiceCall()) {
                                Log.e(logTag, "switchOutVoiceCall fail")
                                showVoiceCallError("Failed to switch out voice call.")
                            }
                        }
                    } else {
                        if (!switchToVoiceCall()) {
                            Log.e(logTag, "switchToVoiceCall fail")
                            showVoiceCallError(audioRecordHandle.getVoiceCallStartError())
                        }
                    }
                } catch (e: JSONException) {
                    e.printStackTrace()
                }
            }
            "stop_capture" -> {
                Log.d(logTag, "from rust:stop_capture")
                stopCapture()
            }
            "half_scale" -> {
                val halfScale = arg1.toBoolean()
                if (isHalfScale != halfScale) {
                    isHalfScale = halfScale
                    updateScreenInfo(resources.configuration.orientation)
                }
                
            }
            else -> {
            }
        }
    }

    private var serviceLooper: Looper? = null
    private var serviceHandler: Handler? = null

    private val powerManager: PowerManager by lazy { applicationContext.getSystemService(Context.POWER_SERVICE) as PowerManager }
    private val wakeLock: PowerManager.WakeLock by lazy { powerManager.newWakeLock(PowerManager.ACQUIRE_CAUSES_WAKEUP or PowerManager.SCREEN_BRIGHT_WAKE_LOCK, "rustdesk:wakelock")}

    companion object {
        private var _isReady = false // media permission ready status
        private var _isStart = false // screen capture start status
        private var _isAudioStart = false // audio capture start status
        val isReady: Boolean
            get() = _isReady
        val isStart: Boolean
            get() = _isStart
        val isAudioStart: Boolean
            get() = _isAudioStart
    }

    private val logTag = "LOG_SERVICE"
    private val useVP9 = false
    private val binder = LocalBinder()

    private var reuseVirtualDisplay = Build.VERSION.SDK_INT > 33

    // video
    private var mediaProjection: MediaProjection? = null
    private var mediaProjectionCallback: MediaProjection.Callback? = null
    private var captureRestartPending = false
    private var captureRestartInVoiceCall = false
    private val mediaProjectionResultReceiver =
        object : ResultReceiver(Handler(Looper.getMainLooper())) {
            override fun onReceiveResult(resultCode: Int, resultData: Bundle?) {
                if (resultCode == RES_FAILED) {
                    cancelMediaProjectionRecovery()
                }
            }
        }
    private var mediaProjectionForegroundService = false
    private var microphoneForegroundService = false
    private var surface: Surface? = null
    private val sendVP9Thread = Executors.newSingleThreadExecutor()
    private var videoEncoder: MediaCodec? = null
    private var imageReader: ImageReader? = null
    private var virtualDisplay: VirtualDisplay? = null

    // audio
    private val audioRecordHandle = AudioRecordHandle(this, { isStart }, { isAudioStart })

    // notification
    private lateinit var notificationManager: NotificationManager
    private lateinit var notificationChannel: String
    private lateinit var notificationBuilder: NotificationCompat.Builder

    override fun onCreate() {
        super.onCreate()
        Log.d(logTag,"MainService onCreate, sdk int:${Build.VERSION.SDK_INT} reuseVirtualDisplay:$reuseVirtualDisplay")
        FFI.init(this)
        HandlerThread("Service", Process.THREAD_PRIORITY_BACKGROUND).apply {
            start()
            serviceLooper = looper
            serviceHandler = Handler(looper)
        }
        updateScreenInfo(resources.configuration.orientation)
        initNotification()

        // keep the config dir same with flutter
        val prefs = applicationContext.getSharedPreferences(KEY_SHARED_PREFERENCES, FlutterActivity.MODE_PRIVATE)
        val configPath = prefs.getString(KEY_APP_DIR_CONFIG_PATH, "") ?: ""
        val homePath = applicationContext.getExternalFilesDir(null)?.absolutePath
            ?: applicationContext.filesDir.absolutePath
        FFI.startServer(configPath, homePath, "")

        createForegroundNotification()
        agentStop = AgentStop(this).also { it.start() }
        rigInvite = RigInvite(this).also { it.start() }
    }

    /// RigDesk: the connections whose Rig agent request is on the notifications.
    private val rigRequests: MutableSet<Int> = Collections.synchronizedSet(HashSet())

    /// RigDesk: the connections let in while the screen is not captured: capture starts for them once it is allowed.
    private val noPicture: MutableSet<Int> = Collections.synchronizedSet(HashSet())

    private var agentStop: AgentStop? = null
    private var rigInvite: RigInvite? = null

    override fun onDestroy() {
        agentStop?.close()
        agentStop = null
        rigInvite?.close()
        rigInvite = null
        checkMediaPermission()
        stopService(Intent(this, FloatingWindowService::class.java))
        super.onDestroy()
    }

    // Swiping the app away from recents destroys the UI but this service keeps
    // the process alive, so outgoing sessions would stay connected with no way
    // to close them. Incoming connections are unaffected: the service keeps
    // running so the device stays reachable.
    override fun onTaskRemoved(rootIntent: Intent?) {
        Log.d(logTag, "onTaskRemoved, closing outgoing sessions")
        FFI.closeAllSessions()
        super.onTaskRemoved(rootIntent)
    }

    private var isHalfScale: Boolean? = null;
    private fun updateScreenInfo(orientation: Int) {
        var w: Int
        var h: Int
        var dpi: Int
        val windowManager = getSystemService(Context.WINDOW_SERVICE) as WindowManager

        @Suppress("DEPRECATION")
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.R) {
            val m = windowManager.maximumWindowMetrics
            w = m.bounds.width()
            h = m.bounds.height()
            dpi = resources.configuration.densityDpi
        } else {
            val dm = DisplayMetrics()
            windowManager.defaultDisplay.getRealMetrics(dm)
            w = dm.widthPixels
            h = dm.heightPixels
            dpi = dm.densityDpi
        }

        val max = max(w,h)
        val min = min(w,h)
        if (orientation == ORIENTATION_LANDSCAPE) {
            w = max
            h = min
        } else {
            w = min
            h = max
        }
        Log.d(logTag,"updateScreenInfo:w:$w,h:$h")
        var scale = 1
        if (w != 0 && h != 0) {
            if (isHalfScale == true && (w > MAX_SCREEN_SIZE || h > MAX_SCREEN_SIZE)) {
                scale = 2
                w /= scale
                h /= scale
                dpi /= scale
            }
            if (SCREEN_INFO.width != w) {
                SCREEN_INFO.width = w
                SCREEN_INFO.height = h
                SCREEN_INFO.scale = scale
                SCREEN_INFO.dpi = dpi
                if (isStart) {
                    stopCapture()
                    FFI.refreshScreen()
                    startCapture()
                } else {
                    FFI.refreshScreen()
                }
            }

        }
    }

    override fun onBind(intent: Intent): IBinder {
        Log.d(logTag, "service onBind")
        return binder
    }

    inner class LocalBinder : Binder() {
        init {
            Log.d(logTag, "LocalBinder init")
        }

        fun getService(): MainService = this@MainService
    }

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        Log.d("whichService", "this service: ${Thread.currentThread()}")
        super.onStartCommand(intent, flags, startId)
        if (intent?.action == ACT_INIT_MEDIA_PROJECTION_AND_SERVICE) {
            if (intent.getBooleanExtra(EXT_INIT_FROM_BOOT, false)) {
                FFI.startService()
            }
            Log.d(logTag, "service starting: ${startId}:${Thread.currentThread()}")
            val mediaProjectionManager =
                getSystemService(MEDIA_PROJECTION_SERVICE) as MediaProjectionManager

            intent.getParcelableExtra<Intent>(EXT_MEDIA_PROJECTION_RES_INTENT)?.let {
                replaceMediaProjection(mediaProjectionManager, it)
            } ?: let {
                Log.d(logTag, "getParcelableExtra intent null, invoke requestMediaProjection")
                requestMediaProjection()
            }
        }
        if (intent?.action == ACT_LOGIN_REQ_NOTIFY) {
            onRigRequestAnswered(intent)
        }
        if (intent?.action == ACT_RIG_DISCONNECT) {
            val clientID = intent.getIntExtra(EXT_LOGIN_REQ_ID, -1)
            if (clientID >= 0) FFI.rigDisconnect(clientID)
        }
        intent?.let { rigInvite?.handle(it) }
        return START_NOT_STICKY // don't use sticky (auto restart), the new service (from auto restart) will lose control
    }

    override fun onConfigurationChanged(newConfig: Configuration) {
        super.onConfigurationChanged(newConfig)
        updateScreenInfo(newConfig.orientation)
    }

    private fun requestMediaProjection(recovery: Boolean = false) {
        val intent = Intent(this, PermissionRequestTransparentActivity::class.java).apply {
            action = ACT_REQUEST_MEDIA_PROJECTION
            flags = Intent.FLAG_ACTIVITY_NEW_TASK
            if (recovery) {
                putExtra(EXT_MEDIA_PROJECTION_RESULT_RECEIVER, mediaProjectionResultReceiver)
            }
        }
        startActivity(intent)
    }

    @Synchronized
    private fun cancelMediaProjectionRecovery() {
        captureRestartPending = false
        captureRestartInVoiceCall = false
    }

    @SuppressLint("WrongConstant")
    private fun createSurface(): Surface? {
        return if (useVP9) {
            // TODO
            null
        } else {
            Log.d(logTag, "ImageReader.newInstance:INFO:$SCREEN_INFO")
            imageReader =
                ImageReader.newInstance(
                    SCREEN_INFO.width,
                    SCREEN_INFO.height,
                    PixelFormat.RGBA_8888,
                    4
                ).apply {
                    setOnImageAvailableListener({ imageReader: ImageReader ->
                        try {
                            // If not call acquireLatestImage, listener will not be called again
                            imageReader.acquireLatestImage().use { image ->
                                if (image == null || !isStart) return@setOnImageAvailableListener
                                val planes = image.planes
                                val buffer = planes[0].buffer
                                buffer.rewind()
                                FFI.onVideoFrameUpdate(buffer)
                            }
                        } catch (ignored: java.lang.Exception) {
                        }
                    }, serviceHandler)
                }
            Log.d(logTag, "ImageReader.setOnImageAvailableListener done")
            imageReader?.surface
        }
    }

    private fun releaseMediaProjection() {
        val projection = mediaProjection
        val callback = mediaProjectionCallback
        mediaProjection = null
        mediaProjectionCallback = null
        if (projection != null && callback != null) {
            projection.unregisterCallback(callback)
        }
        projection?.stop()
    }

    @Synchronized
    private fun handleMediaProjectionStopped(stoppedProjection: MediaProjection) {
        if (mediaProjection !== stoppedProjection) {
            return
        }
        Log.d(logTag, "MediaProjection stopped")
        setMediaProjectionForegroundService(false)
        stopCapture()
        virtualDisplay?.release()
        virtualDisplay = null
        mediaProjection = null
        mediaProjectionCallback = null
        _isReady = false
        checkMediaPermission()
    }

    @Synchronized
    private fun replaceMediaProjection(
        mediaProjectionManager: MediaProjectionManager,
        resultIntent: Intent,
    ) {
        val wasCapturing = isStart
        val restartCapture = wasCapturing || captureRestartPending || noPicture.isNotEmpty()
        val restartInVoiceCall = if (wasCapturing) {
            audioRecordHandle.isVoiceCallActive()
        } else {
            captureRestartInVoiceCall
        }
        val hadProjection = mediaProjection != null
        if (!setMediaProjectionForegroundService(true)) {
            if (!hadProjection) {
                cancelMediaProjectionRecovery()
                _isReady = false
                checkMediaPermission()
            }
            return
        }
        val projection =
            mediaProjectionManager.getMediaProjection(Activity.RESULT_OK, resultIntent)
        if (projection == null) {
            if (!hadProjection) {
                cancelMediaProjectionRecovery()
                _isReady = false
                setMediaProjectionForegroundService(false)
                checkMediaPermission()
            }
            return
        }
        if (wasCapturing) {
            stopCapture()
        }
        captureRestartPending = restartCapture
        virtualDisplay?.release()
        virtualDisplay = null
        releaseMediaProjection()
        val callback = object : MediaProjection.Callback() {
            override fun onStop() {
                handleMediaProjectionStopped(projection)
            }
        }
        projection.registerCallback(callback, Handler(Looper.getMainLooper()))
        mediaProjection = projection
        mediaProjectionCallback = callback
        _isReady = true
        checkMediaPermission()
        if (restartCapture) {
            captureRestartPending = false
            startCapture(restartInVoiceCall)
        }
    }

    private fun showVoiceCallError(message: String) {
        Handler(Looper.getMainLooper()).post {
            MainActivity.flutterMethodChannel?.invokeMethod("msgbox", mapOf(
                "type" to "custom-nook-nocancel-hasclose-error",
                "title" to "Voice call",
                "text" to message))
        }
    }

    @Synchronized
    private fun startMicrophoneCapture(startAudio: () -> Boolean): Boolean {
        if (!setMicrophoneForegroundService(true)) {
            return false
        }
        if (startAudio()) {
            return true
        }
        setMicrophoneForegroundService(false)
        return false
    }

    @Synchronized
    private fun stopMicrophoneCapture(stopAudio: () -> Boolean): Boolean {
        val stopped = stopAudio()
        val foregroundServiceUpdated = setMicrophoneForegroundService(false)
        return stopped && foregroundServiceUpdated
    }

    @Synchronized
    private fun switchToVoiceCall(): Boolean {
        if (captureRestartPending) {
            captureRestartInVoiceCall = true
        }
        return startMicrophoneCapture {
            audioRecordHandle.switchToVoiceCall(mediaProjection)
        }
    }

    @Synchronized
    private fun switchOutVoiceCall(): Boolean {
        captureRestartInVoiceCall = false
        val switched = audioRecordHandle.switchOutVoiceCall(mediaProjection)
        val foregroundServiceUpdated = setMicrophoneForegroundService(false)
        return switched && foregroundServiceUpdated
    }

    @Synchronized
    fun onVoiceCallStarted(): Boolean {
        if (captureRestartPending) {
            captureRestartInVoiceCall = true
        }
        return startMicrophoneCapture {
            audioRecordHandle.onVoiceCallStarted(mediaProjection)
        }
    }

    @Synchronized
    fun onVoiceCallClosed(): Boolean {
        captureRestartInVoiceCall = false
        return stopMicrophoneCapture {
            audioRecordHandle.onVoiceCallClosed(mediaProjection)
        }
    }

    fun startCapture(): Boolean {
        return startCapture(false)
    }

    @Synchronized
    private fun startCapture(inVoiceCall: Boolean): Boolean {
        if (isStart) {
            return true
        }
        if (mediaProjection == null) {
            Log.w(logTag, "startCapture fail,mediaProjection is null")
            return false
        }
        captureRestartInVoiceCall = inVoiceCall
        
        updateScreenInfo(resources.configuration.orientation)
        Log.d(logTag, "Start Capture")
        surface = createSurface()

        val videoStarted = if (useVP9) {
            startVP9VideoRecorder(mediaProjection!!)
        } else {
            startRawVideoRecorder(mediaProjection!!)
        }
        if (!videoStarted) {
            if (!captureRestartPending) {
                captureRestartInVoiceCall = false
            }
            releaseFailedVideoCapture()
            return false
        }

        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.R) {
            val audioStarted = if (inVoiceCall) {
                switchToVoiceCall()
            } else {
                audioRecordHandle.createAudioRecorder(false, mediaProjection) &&
                        audioRecordHandle.startAudioRecorder()
            }
            Log.d(logTag, if (audioStarted) "audio recorder start" else "audio recorder start failed")
        }
        captureRestartInVoiceCall = false
        checkMediaPermission()
        _isStart = true
        FFI.setFrameRawEnable("video",true)
        MainActivity.rdClipboardManager?.setCaptureStarted(_isStart)
        noPicture.toTypedArray().forEach {
            noPicture.remove(it)
            cancelNotification(it)
        }
        return true
    }

    private fun releaseFailedVideoCapture() {
        imageReader?.close()
        imageReader = null
        videoEncoder?.let {
            it.signalEndOfInputStream()
            it.stop()
            it.release()
        }
        videoEncoder = null
        surface?.release()
        surface = null
    }

    @Synchronized
    fun stopCapture() {
        Log.d(logTag, "Stop Capture")
        captureRestartPending = false
        captureRestartInVoiceCall = false
        FFI.setFrameRawEnable("video",false)
        _isStart = false
        MainActivity.rdClipboardManager?.setCaptureStarted(_isStart)
        // release video
        if (reuseVirtualDisplay) {
            // The virtual display video projection can be paused by calling `setSurface(null)`.
            // https://developer.android.com/reference/android/hardware/display/VirtualDisplay.Callback
            // https://learn.microsoft.com/en-us/dotnet/api/android.hardware.display.virtualdisplay.callback.onpaused?view=net-android-34.0
            virtualDisplay?.setSurface(null)
        } else {
            virtualDisplay?.release()
        }
        // suface needs to be release after `imageReader.close()` to imageReader access released surface
        // https://github.com/rustdesk/rustdesk/issues/4118#issuecomment-1515666629
        imageReader?.close()
        imageReader = null
        videoEncoder?.let {
            it.signalEndOfInputStream()
            it.stop()
            it.release()
        }
        if (!reuseVirtualDisplay) {
            virtualDisplay = null
        }
        videoEncoder = null
        // suface needs to be release after `imageReader.close()` to imageReader access released surface
        // https://github.com/rustdesk/rustdesk/issues/4118#issuecomment-1515666629
        surface?.release()

        // release audio
        stopMicrophoneCapture {
            _isAudioStart = false
            audioRecordHandle.tryReleaseAudio()
            true
        }
    }

    fun destroy() {
        Log.d(logTag, "destroy service")
        _isReady = false
        _isAudioStart = false

        stopCapture()

        if (reuseVirtualDisplay) {
            virtualDisplay?.release()
            virtualDisplay = null
        }

        releaseMediaProjection()
        mediaProjectionForegroundService = false
        microphoneForegroundService = false
        checkMediaPermission()
        stopForeground(true)
        stopService(Intent(this, FloatingWindowService::class.java))
        stopSelf()
    }

    fun checkMediaPermission(): Boolean {
        Handler(Looper.getMainLooper()).post {
            MainActivity.flutterMethodChannel?.invokeMethod(
                "on_state_changed",
                mapOf("name" to "media", "value" to isReady.toString())
            )
        }
        Handler(Looper.getMainLooper()).post {
            MainActivity.flutterMethodChannel?.invokeMethod(
                "on_state_changed",
                mapOf("name" to "input", "value" to InputService.isOpen.toString())
            )
        }
        return isReady
    }

    private fun startRawVideoRecorder(mp: MediaProjection): Boolean {
        Log.d(logTag, "startRawVideoRecorder,screen info:$SCREEN_INFO")
        val captureSurface = surface
        if (captureSurface == null) {
            Log.d(logTag, "startRawVideoRecorder failed,surface is null")
            return false
        }
        return createOrSetVirtualDisplay(mp, captureSurface)
    }

    private fun startVP9VideoRecorder(mp: MediaProjection): Boolean {
        createMediaCodec()
        val encoder = videoEncoder ?: return false
        val inputSurface = encoder.createInputSurface()
        surface = inputSurface
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.R) {
            inputSurface.setFrameRate(1F, FRAME_RATE_COMPATIBILITY_DEFAULT)
        }
        encoder.setCallback(cb)
        encoder.start()
        return createOrSetVirtualDisplay(mp, inputSurface)
    }

    // https://github.com/bk138/droidVNC-NG/blob/b79af62db5a1c08ed94e6a91464859ffed6f4e97/app/src/main/java/net/christianbeier/droidvnc_ng/MediaProjectionService.java#L250
    // Reuse virtualDisplay if it exists, to avoid media projection confirmation dialog every connection.
    private fun createOrSetVirtualDisplay(mp: MediaProjection, s: Surface): Boolean {
        return try {
            val existingDisplay = virtualDisplay
            if (existingDisplay != null) {
                existingDisplay.resize(SCREEN_INFO.width, SCREEN_INFO.height, SCREEN_INFO.dpi)
                existingDisplay.setSurface(s)
                true
            } else {
                val display = mp.createVirtualDisplay(
                    "RustDeskVD",
                    SCREEN_INFO.width, SCREEN_INFO.height, SCREEN_INFO.dpi, VIRTUAL_DISPLAY_FLAG_AUTO_MIRROR,
                    s, null, null
                )
                if (display == null) {
                    Log.e(logTag, "createOrSetVirtualDisplay failed")
                    handleVirtualDisplayFailure()
                } else {
                    virtualDisplay = display
                    true
                }
            }
        } catch (e: SecurityException) {
            Log.w(logTag, "createOrSetVirtualDisplay: got SecurityException", e)
            handleVirtualDisplayFailure()
        }
    }

    private fun handleVirtualDisplayFailure(): Boolean {
        captureRestartPending = true
        virtualDisplay?.release()
        virtualDisplay = null
        releaseMediaProjection()
        setMediaProjectionForegroundService(false)
        _isReady = false
        checkMediaPermission()
        requestMediaProjection(true)
        return false
    }

    private val cb: MediaCodec.Callback = object : MediaCodec.Callback() {
        override fun onInputBufferAvailable(codec: MediaCodec, index: Int) {}
        override fun onOutputFormatChanged(codec: MediaCodec, format: MediaFormat) {}

        override fun onOutputBufferAvailable(
            codec: MediaCodec,
            index: Int,
            info: MediaCodec.BufferInfo
        ) {
            codec.getOutputBuffer(index)?.let { buf ->
                sendVP9Thread.execute {
                    val byteArray = ByteArray(buf.limit())
                    buf.get(byteArray)
                    // sendVp9(byteArray)
                    codec.releaseOutputBuffer(index, false)
                }
            }
        }

        override fun onError(codec: MediaCodec, e: MediaCodec.CodecException) {
            Log.e(logTag, "MediaCodec.Callback error:$e")
        }
    }

    private fun createMediaCodec() {
        Log.d(logTag, "MediaFormat.MIMETYPE_VIDEO_VP9 :$MIME_TYPE")
        videoEncoder = MediaCodec.createEncoderByType(MIME_TYPE)
        val mFormat =
            MediaFormat.createVideoFormat(MIME_TYPE, SCREEN_INFO.width, SCREEN_INFO.height)
        mFormat.setInteger(MediaFormat.KEY_BIT_RATE, VIDEO_KEY_BIT_RATE)
        mFormat.setInteger(MediaFormat.KEY_FRAME_RATE, VIDEO_KEY_FRAME_RATE)
        mFormat.setInteger(
            MediaFormat.KEY_COLOR_FORMAT,
            MediaCodecInfo.CodecCapabilities.COLOR_FormatYUV420Flexible
        )
        mFormat.setInteger(MediaFormat.KEY_I_FRAME_INTERVAL, 5)
        try {
            videoEncoder!!.configure(mFormat, null, null, MediaCodec.CONFIGURE_FLAG_ENCODE)
        } catch (e: Exception) {
            Log.e(logTag, "mEncoder.configure fail!")
        }
    }

    private fun initNotification() {
        notificationManager = getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager
        notificationChannel = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            val channelId = "RustDesk"
            val channelName = "RigDesk service"
            val channel = NotificationChannel(
                channelId,
                channelName, NotificationManager.IMPORTANCE_HIGH
            ).apply {
                description = "RigDesk's screen sharing and who is connected"
            }
            channel.lightColor = Color.BLUE
            channel.lockscreenVisibility = Notification.VISIBILITY_PRIVATE
            notificationManager.createNotificationChannel(channel)
            channelId
        } else {
            ""
        }
        notificationBuilder = NotificationCompat.Builder(this, notificationChannel)
    }

    @SuppressLint("UnspecifiedImmutableFlag")
    private fun createForegroundNotification() {
        val intent = Intent(this, MainActivity::class.java).apply {
            flags = Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_RESET_TASK_IF_NEEDED
            action = Intent.ACTION_MAIN
            addCategory(Intent.CATEGORY_LAUNCHER)
            putExtra("type", type)
        }
        val pendingIntent = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.M) {
            PendingIntent.getActivity(this, 0, intent, FLAG_UPDATE_CURRENT or FLAG_IMMUTABLE)
        } else {
            PendingIntent.getActivity(this, 0, intent, FLAG_UPDATE_CURRENT)
        }
        val notification = notificationBuilder
            .setOngoing(true)
            .setSmallIcon(R.mipmap.ic_stat_logo)
            .setDefaults(Notification.DEFAULT_ALL)
            .setAutoCancel(true)
            .setPriority(NotificationCompat.PRIORITY_DEFAULT)
            .setContentTitle(DEFAULT_NOTIFY_TITLE)
            .setContentText(translate(DEFAULT_NOTIFY_TEXT))
            .setGroup(SERVICE_GROUP)
            .setOnlyAlertOnce(true)
            .setContentIntent(pendingIntent)
            .setColor(ContextCompat.getColor(this, R.color.primary))
            .setWhen(System.currentTimeMillis())
            .build()
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
            startForeground(DEFAULT_NOTIFY_ID, notification, foregroundServiceType())
        } else {
            startForeground(DEFAULT_NOTIFY_ID, notification)
        }
    }

    @RequiresApi(Build.VERSION_CODES.Q)
    private fun foregroundServiceType(): Int {
        var serviceType = ServiceInfo.FOREGROUND_SERVICE_TYPE_NONE
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.UPSIDE_DOWN_CAKE) {
            // Keep a valid FGS type while the unattended host is idle and no capture type is active.
            serviceType = serviceType or ServiceInfo.FOREGROUND_SERVICE_TYPE_SPECIAL_USE
        }
        if (mediaProjectionForegroundService) {
            serviceType = serviceType or ServiceInfo.FOREGROUND_SERVICE_TYPE_MEDIA_PROJECTION
        }
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.R && microphoneForegroundService) {
            serviceType = serviceType or ServiceInfo.FOREGROUND_SERVICE_TYPE_MICROPHONE
        }
        return serviceType
    }

    private fun setMediaProjectionForegroundService(enabled: Boolean): Boolean {
        return updateForegroundServiceTypes(enabled, microphoneForegroundService)
    }

    private fun setMicrophoneForegroundService(enabled: Boolean): Boolean {
        return updateForegroundServiceTypes(mediaProjectionForegroundService, enabled)
    }

    private fun updateForegroundServiceTypes(
        mediaProjectionEnabled: Boolean,
        microphoneEnabled: Boolean,
    ): Boolean {
        if (mediaProjectionForegroundService == mediaProjectionEnabled &&
            microphoneForegroundService == microphoneEnabled) {
            return true
        }
        val previousMediaProjection = mediaProjectionForegroundService
        val previousMicrophone = microphoneForegroundService
        mediaProjectionForegroundService = mediaProjectionEnabled
        microphoneForegroundService = microphoneEnabled
        return try {
            createForegroundNotification()
            true
        } catch (error: SecurityException) {
            mediaProjectionForegroundService = previousMediaProjection
            microphoneForegroundService = previousMicrophone
            Log.e(logTag, "Failed to update foreground service types", error)
            false
        } catch (error: IllegalStateException) {
            mediaProjectionForegroundService = previousMediaProjection
            microphoneForegroundService = previousMicrophone
            Log.e(logTag, "Failed to update foreground service types", error)
            false
        }
    }

    private fun loginRequestNotification(
        clientID: Int,
        type: String,
        username: String,
        peerId: String
    ) {
        if (peerId == RIG_KNOCK_ID) {
            rigRequestNotification(clientID, username)
            return
        }
        val notification = notificationBuilder
            .setOngoing(false)
            .setPriority(NotificationCompat.PRIORITY_MAX)
            .setContentTitle(translate("Do you accept?"))
            .setGroup(clientGroup(clientID))
            .setContentText("$type:$username-$peerId")
            // .setStyle(MediaStyle().setShowActionsInCompactView(0, 1))
            // .addAction(R.drawable.check_blue, "check", genLoginRequestPendingIntent(true))
            // .addAction(R.drawable.close_red, "close", genLoginRequestPendingIntent(false))
            .build()
        notificationManager.notify(getClientNotifyID(clientID), notification)
    }

    /// RigDesk: a Rig agent asks to join, while the operator is asked in Rig too: Allow and Deny answer it from the
    /// notification itself, as the app's own dialog does. Allow is there only for a knock that proved Rig's paired key.
    private fun rigRequestNotification(clientID: Int, username: String) {
        val openApp = rigRequestOpenApp(clientID)
        // Android 15 shows only the public version while this device's screen is being shared, with no buttons: it hides
        // the request and its Allow from whoever watches, so this says where to answer without naming the agent.
        val whileHidden = NotificationCompat.Builder(this, notificationChannel)
            .setSmallIcon(R.mipmap.ic_stat_logo)
            .setContentTitle("A Rig agent is trying to join this device")
            .setContentText("Open RigDesk to answer, or the operator answers in Rig.")
            .setContentIntent(openApp)
            .setColor(ContextCompat.getColor(this, R.color.primary))
            .build()
        val builder = NotificationCompat.Builder(this, notificationChannel)
            .setSmallIcon(R.mipmap.ic_stat_logo)
            .setOngoing(false)
            .setAutoCancel(false)
            .setPriority(NotificationCompat.PRIORITY_MAX)
            .setCategory(NotificationCompat.CATEGORY_CALL)
            .setContentTitle("$username is trying to join this device")
            .setGroup(clientGroup(clientID))
            .setContentText("Allow it here, or the operator answers in Rig.")
            .setContentIntent(openApp)
            .setPublicVersion(whileHidden)
            .setColor(ContextCompat.getColor(this, R.color.primary))
            // Only if the request's end never reaches this service.
            .setTimeoutAfter(10 * 60 * 1000L)
        if (FFI.rigKnockProved(clientID)) {
            builder.addAction(0, "Allow", rigRequestIntent(clientID, true))
        }
        builder.addAction(0, "Deny", rigRequestIntent(clientID, false))
        rigRequests.add(clientID)
        notificationManager.notify(getClientNotifyID(clientID), builder.build())
    }

    private fun rigRequestOpenApp(clientID: Int): PendingIntent {
        val intent = Intent(this, MainActivity::class.java).apply {
            flags = Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_RESET_TASK_IF_NEEDED
            action = Intent.ACTION_MAIN
            addCategory(Intent.CATEGORY_LAUNCHER)
        }
        val flags = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.M) FLAG_UPDATE_CURRENT or FLAG_IMMUTABLE else FLAG_UPDATE_CURRENT
        return PendingIntent.getActivity(this, getClientNotifyID(clientID), intent, flags)
    }

    private fun rigRequestIntent(clientID: Int, allow: Boolean): PendingIntent {
        val intent = Intent(this, MainService::class.java).apply {
            action = ACT_LOGIN_REQ_NOTIFY
            putExtra(EXT_LOGIN_REQ_ID, clientID)
            putExtra(EXT_LOGIN_REQ_NOTIFY, allow)
        }
        val flags = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.M) FLAG_UPDATE_CURRENT or FLAG_IMMUTABLE else FLAG_UPDATE_CURRENT
        return PendingIntent.getService(this, clientID * 2 + if (allow) 1 else 0, intent, flags)
    }

    /// RigDesk: the app's own prompt for this login, if it shows one, has nothing left to answer. Told from here: on the emulator
    /// the prompt stayed up after Deny, withdrawal and lapse, while this service heard each connection end.
    private fun loginPromptDone(clientID: Int) {
        Handler(Looper.getMainLooper()).post {
            MainActivity.flutterMethodChannel?.invokeMethod("login_prompt_done", clientID)
        }
    }

    private fun onRigRequestAnswered(intent: Intent) {
        val clientID = intent.getIntExtra(EXT_LOGIN_REQ_ID, -1)
        val allow = intent.getBooleanExtra(EXT_LOGIN_REQ_NOTIFY, false)
        if (clientID < 0) return
        val answered = FFI.cmLoginRes(clientID, allow)
        if (!answered) {
            Log.w(logTag, "the Rig request $clientID could not be answered from its notification")
        }
        // With the app closed nothing else starts it: the dialog's Accept does, and a login that is in at once.
        val noCapture = answered && allow && !startCapture()
        cancelNotification(clientID)
        if (answered && allow) {
            loginPromptDone(clientID)
        }
        if (noCapture) {
            noPictureNotification(clientID, "The Rig agent")
        }
    }

    /// RigDesk: whoever was let in sees nothing until capture runs, and the person at the phone is the one who can start it.
    @Synchronized
    private fun noPictureNotification(clientID: Int, who: String) {
        if (isStart) return
        noPicture.add(clientID)
        val notification = notificationBuilder
            .setOngoing(false)
            .setPriority(NotificationCompat.PRIORITY_MAX)
            .setContentTitle("$who can't see this screen")
            .setGroup(clientGroup(clientID))
            .setContentText(if (isReady) "RigDesk could not start screen capture" else "Screen capture is off: tap Start service in RigDesk")
            .build()
        notificationManager.notify(getClientNotifyID(clientID), notification)
    }

    /// RigDesk: a Rig agent's session is in. The title says who ("<agent> joined") and the text opens with how ("By your Rig
    /// Accept, saved password.", base::rig_knock's Joined::said), since a collapsed row cuts the title's end; with Disconnect, never a "Do you accept?" for a
    /// login that is already in. While the screen is shared Android 15 shows only the public version, without buttons, so
    /// that says the same and opens the app, whose connection card has Disconnect.
    private fun rigJoinedNotification(clientID: Int, joined: String, said: String) {
        loginPromptDone(clientID)
        cancelNotification(clientID)
        val openApp = rigRequestOpenApp(clientID)
        val sharedWords = "$said Open RigDesk to disconnect it."
        val whileShared = NotificationCompat.Builder(this, notificationChannel)
            .setSmallIcon(R.mipmap.ic_stat_logo)
            .setContentTitle(joined)
            .setContentText(sharedWords)
            .setStyle(NotificationCompat.BigTextStyle().bigText(sharedWords))
            .setContentIntent(openApp)
            .setColor(ContextCompat.getColor(this, R.color.primary))
            .build()
        val disconnect = Intent(this, MainService::class.java).apply {
            action = ACT_RIG_DISCONNECT
            putExtra(EXT_LOGIN_REQ_ID, clientID)
        }
        val flags = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.M) FLAG_UPDATE_CURRENT or FLAG_IMMUTABLE else FLAG_UPDATE_CURRENT
        val words = "$said It can see and use this phone until you disconnect it."
        val notification = NotificationCompat.Builder(this, notificationChannel)
            .setSmallIcon(R.mipmap.ic_stat_logo)
            .setOngoing(true)
            .setPriority(NotificationCompat.PRIORITY_MAX)
            .setContentTitle(joined)
            .setContentText(words)
            .setStyle(NotificationCompat.BigTextStyle().bigText(words))
            .setContentIntent(openApp)
            .setPublicVersion(whileShared)
            .setGroup(clientGroup(clientID))
            .setColor(ContextCompat.getColor(this, R.color.primary))
            .addAction(0, "Disconnect", PendingIntent.getService(this, clientID * 2 + 1_000_001, disconnect, flags))
            .build()
        rigRequests.add(clientID)
        notificationManager.notify(getClientNotifyID(clientID), notification)
    }

    private fun onClientAuthorizedNotification(
        clientID: Int,
        type: String,
        username: String,
        peerId: String
    ) {
        cancelNotification(clientID)
        val notification = notificationBuilder
            .setOngoing(false)
            .setPriority(NotificationCompat.PRIORITY_MAX)
            .setContentTitle("$type ${translate("Established")}")
            .setGroup(clientGroup(clientID))
            .setContentText("$username - $peerId")
            .build()
        notificationManager.notify(getClientNotifyID(clientID), notification)
    }

    private fun voiceCallRequestNotification(
        clientID: Int,
        type: String,
        username: String,
        peerId: String
    ) {
        val notification = notificationBuilder
            .setOngoing(false)
            .setPriority(NotificationCompat.PRIORITY_MAX)
            .setContentTitle(translate("Do you accept?"))
            .setGroup(clientGroup(clientID))
            .setContentText("$type:$username-$peerId")
            .build()
        notificationManager.notify(getClientNotifyID(clientID), notification)
    }

    /// Every notification here names its own group: Android autogroups an app's ungrouped notifications under a summary
    /// whose public face, while the screen is shared, is the bare app name, which hides each one behind a "RigDesk" row.
    /// `notificationBuilder` is shared, so each use sets the group it means rather than keeping the last one's.
    private fun clientGroup(clientID: Int) = "rig-client-$clientID"

    private fun getClientNotifyID(clientID: Int): Int {
        return clientID + NOTIFY_ID_OFFSET
    }

    fun cancelNotification(clientID: Int) {
        rigRequests.remove(clientID)
        notificationManager.cancel(getClientNotifyID(clientID))
    }

    @SuppressLint("UnspecifiedImmutableFlag")
    private fun genLoginRequestPendingIntent(res: Boolean): PendingIntent {
        val intent = Intent(this, MainService::class.java).apply {
            action = ACT_LOGIN_REQ_NOTIFY
            putExtra(EXT_LOGIN_REQ_NOTIFY, res)
        }
        return if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.M) {
            PendingIntent.getService(this, 111, intent, FLAG_IMMUTABLE)
        } else {
            PendingIntent.getService(this, 111, intent, FLAG_UPDATE_CURRENT)
        }
    }

    private fun setTextNotification(_title: String?, _text: String?) {
        val title = _title ?: DEFAULT_NOTIFY_TITLE
        val text = _text ?: translate(DEFAULT_NOTIFY_TEXT)
        val notification = notificationBuilder
            .clearActions()
            .setStyle(null)
            .setGroup(SERVICE_GROUP)
            .setContentTitle(title)
            .setContentText(text)
            .build()
        notificationManager.notify(DEFAULT_NOTIFY_ID, notification)
    }
}
