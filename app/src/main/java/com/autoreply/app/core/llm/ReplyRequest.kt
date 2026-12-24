package com.autoreply.app.core.llm

/** Builds one transcript, maintaining alternating roles for OpenAI-compatible gateways. */
internal object ReplyRequest {
    fun messages(system: String, history: List<LlmClient.Message>, instruction: String): List<LlmClient.Message> {
        val result = ArrayList<LlmClient.Message>(history.size + 2)
        result += LlmClient.Message("system", system)
        result += history
        val last = result.last()
        if (last.role == "user") {
            result[result.lastIndex] = LlmClient.Message("user", "# 对方刚说\n「${last.content}」\n\n$instruction")
        } else {
            result += LlmClient.Message("user", instruction)
        }
        return result
    }

    class Budget {
        private var lengthRetryUsed = false
        var calls = 0
            private set
        var inputTokens = 0
            private set
        var outputTokens = 0
            private set

        fun request(rewrite: Boolean, send: (Int) -> LlmClient.Result): LlmClient.Result {
            fun call(tokens: Int): LlmClient.Result {
                calls++
                val result = send(tokens)
                inputTokens += result.inputTokens
                outputTokens += result.outputTokens
                return result
            }
            val base = if (rewrite) 600 else 400
            val first = call(base)
            if (first is LlmClient.Result.Err && first.emptyContent &&
                first.finishReason.equals("length", ignoreCase = true) && !lengthRetryUsed) {
                lengthRetryUsed = true
                return call(800)
            }
            return first
        }
    }
}
