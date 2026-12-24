package com.autoreply.app.platform

import kotlin.coroutines.Continuation
import kotlin.coroutines.EmptyCoroutineContext
import kotlin.coroutines.startCoroutine
import kotlin.coroutines.suspendCoroutine

/** The scheduler must enqueue on the thread that owns the UI, never run inline. */
internal class ReadDelay(private val enqueue: (Long, () -> Unit) -> Unit) {
    suspend fun <T> after(ms: Long, refresh: () -> T?): T? = suspendCoroutine { continuation ->
        enqueue(ms) { continuation.resumeWith(runCatching(refresh)) }
    }

    fun <T> start(onComplete: (Result<T>) -> Unit, work: suspend () -> T) {
        work.startCoroutine(object : Continuation<T> {
            override val context = EmptyCoroutineContext
            override fun resumeWith(result: Result<T>) = onComplete(result)
        })
    }
}
