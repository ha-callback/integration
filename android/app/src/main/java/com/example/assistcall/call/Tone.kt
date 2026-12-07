package com.example.assistcall.call

import kotlin.math.PI
import kotlin.math.min
import kotlin.math.sin

/** Short sounds generated on the phone (same as the iOS app). */
enum class Tone(private val notes: List<Pair<Double, Double>>) {
    PREANNOUNCE(listOf(660.0 to 0.15, 0.0 to 0.05, 880.0 to 0.2, 0.0 to 0.15)),
    LISTEN(listOf(990.0 to 0.08, 0.0 to 0.05));

    /** 16-bit little-endian mono PCM. */
    fun pcm(rate: Int): ByteArray {
        val samples = ArrayList<Short>()
        for ((freq, seconds) in notes) {
            val count = (seconds * rate).toInt()
            for (i in 0 until count) {
                val edge = min(i, count - i) / (0.005 * rate) // 5 ms fade
                val gain = min(1.0, edge) * 0.3
                samples += (sin(2 * PI * freq * i / rate) * gain * Short.MAX_VALUE).toInt().toShort()
            }
        }
        val out = ByteArray(samples.size * 2)
        samples.forEachIndexed { i, s ->
            out[2 * i] = (s.toInt() and 0xff).toByte()
            out[2 * i + 1] = (s.toInt() shr 8 and 0xff).toByte()
        }
        return out
    }

    companion object {
        fun named(name: String?) = entries.firstOrNull { it.name.equals(name, ignoreCase = true) } ?: PREANNOUNCE
    }
}
