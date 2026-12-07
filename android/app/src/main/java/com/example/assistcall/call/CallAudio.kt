package com.example.assistcall.call

import android.annotation.SuppressLint
import android.content.Context
import android.media.AudioAttributes
import android.media.AudioFormat
import android.media.AudioManager
import android.media.AudioRecord
import android.media.AudioTrack
import android.media.MediaPlayer
import android.media.MediaRecorder
import android.media.audiofx.AcousticEchoCanceler
import android.media.audiofx.NoiseSuppressor
import android.os.Handler
import android.os.Looper
import android.os.SystemClock
import android.util.Log
import java.io.File
import java.util.concurrent.CountDownLatch
import java.util.concurrent.Executors
import java.util.concurrent.TimeUnit
import kotlin.concurrent.thread
import kotlin.math.max
import kotlin.math.min

/**
 * Microphone capture and speaker playback for one call.
 *
 * Capture uses the VOICE_COMMUNICATION source (echo cancellation and noise
 * suppression on most phones) at what Home Assistant's speech-to-text expects:
 * 16 kHz, 16-bit, mono PCM. Playback accepts PCM at any rate, one item at a
 * time, and reports completion on the main thread.
 */
class CallAudio(private val context: Context) {
    private val main = Handler(Looper.getMainLooper())
    private val playback = Executors.newSingleThreadExecutor()
    private val audioManager = context.getSystemService(AudioManager::class.java)
    private var record: AudioRecord? = null
    private var micThread: Thread? = null
    private val effects = mutableListOf<android.media.audiofx.AudioEffect>()
    @Volatile var running = false
        private set
    @Volatile private var stopped = false

    @SuppressLint("MissingPermission") // checked by the caller before answering
    fun start(onCapture: (ByteArray) -> Unit) {
        if (running) return
        audioManager.mode = AudioManager.MODE_IN_COMMUNICATION
        val minBuffer = AudioRecord.getMinBufferSize(RATE, AudioFormat.CHANNEL_IN_MONO, AudioFormat.ENCODING_PCM_16BIT)
        val rec = AudioRecord(
            MediaRecorder.AudioSource.VOICE_COMMUNICATION, RATE,
            AudioFormat.CHANNEL_IN_MONO, AudioFormat.ENCODING_PCM_16BIT, max(minBuffer, 6400),
        )
        if (rec.state != AudioRecord.STATE_INITIALIZED) {
            rec.release()
            throw IllegalStateException("Microphone unavailable")
        }
        if (AcousticEchoCanceler.isAvailable()) {
            AcousticEchoCanceler.create(rec.audioSessionId)?.let { it.enabled = true; effects += it }
        }
        if (NoiseSuppressor.isAvailable()) {
            NoiseSuppressor.create(rec.audioSessionId)?.let { it.enabled = true; effects += it }
        }
        record = rec
        rec.startRecording()
        running = true
        stopped = false
        micThread = thread(name = "assist-call-mic") {
            val buffer = ByteArray(640) // 20 ms
            while (running) {
                val n = rec.read(buffer, 0, buffer.size)
                if (n > 0) onCapture(buffer.copyOf(n))
            }
        }
    }

    fun stop() {
        stopped = true
        if (!running) return
        running = false
        micThread?.join(500)
        record?.run { runCatching { stop() }; release() }
        record = null
        effects.forEach { it.release() }
        effects.clear()
        audioManager.mode = AudioManager.MODE_NORMAL
    }

    fun shutdown() {
        stop()
        playback.shutdownNow()
    }

    /** Play 16-bit little-endian PCM; [done] runs on the main thread. */
    fun playPcm(pcm: ByteArray, rate: Int, channels: Int, done: () -> Unit) {
        playback.execute {
            try {
                playBlocking(pcm, rate, channels)
            } catch (e: Exception) {
                Log.w(TAG, "Playback failed", e)
            }
            main.post(done)
        }
    }

    fun playTone(tone: Tone, done: () -> Unit) = playPcm(tone.pcm(RATE), RATE, 1, done)

    /** Play a downloaded audio file (mp3, wav, ...). */
    fun playFile(file: File, done: () -> Unit) {
        playback.execute {
            val finished = CountDownLatch(1)
            val player = MediaPlayer()
            try {
                player.setAudioAttributes(voiceAttributes())
                player.setDataSource(file.path)
                player.setOnCompletionListener { finished.countDown() }
                player.setOnErrorListener { _, _, _ -> finished.countDown(); true }
                player.prepare()
                player.start()
                finished.await(max(player.duration, 0) + 5000L, TimeUnit.MILLISECONDS)
            } catch (e: Exception) {
                Log.w(TAG, "Could not play $file", e)
            } finally {
                player.release()
                file.delete()
            }
            main.post(done)
        }
    }

    private fun playBlocking(pcm: ByteArray, rate: Int, channels: Int) {
        if (stopped || pcm.isEmpty()) return
        val mask = if (channels == 2) AudioFormat.CHANNEL_OUT_STEREO else AudioFormat.CHANNEL_OUT_MONO
        val minBuffer = AudioTrack.getMinBufferSize(rate, mask, AudioFormat.ENCODING_PCM_16BIT)
        val track = AudioTrack.Builder()
            .setAudioAttributes(voiceAttributes())
            .setAudioFormat(
                AudioFormat.Builder().setSampleRate(rate).setChannelMask(mask)
                    .setEncoding(AudioFormat.ENCODING_PCM_16BIT).build(),
            )
            .setTransferMode(AudioTrack.MODE_STREAM)
            .setBufferSizeInBytes(max(minBuffer, 8192))
            .build()
        try {
            track.play()
            var offset = 0
            while (offset < pcm.size && !stopped) {
                val n = track.write(pcm, offset, min(4096, pcm.size - offset))
                if (n <= 0) break
                offset += n
            }
            // Wait until the last sample has actually been played.
            val frames = pcm.size / (2 * channels)
            val deadline = SystemClock.uptimeMillis() + 2000 + frames * 1000L / rate
            while (!stopped && track.playbackHeadPosition < frames && SystemClock.uptimeMillis() < deadline) {
                Thread.sleep(20)
            }
        } finally {
            runCatching { track.stop() }
            track.release()
        }
    }

    private fun voiceAttributes() = AudioAttributes.Builder()
        .setUsage(AudioAttributes.USAGE_VOICE_COMMUNICATION)
        .setContentType(AudioAttributes.CONTENT_TYPE_SPEECH)
        .build()

    companion object {
        const val RATE = 16000
        private const val TAG = "AssistCall"
    }
}
