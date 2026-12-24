package com.autoreply.app.core.memory

/** SQL kept Android API 26 compatible; migrations are run inside SQLiteOpenHelper's transaction. */
internal object MemorySql {
    const val MERGE_DETAIL_COOLDOWN = """
        UPDATE details SET used_at = (
            SELECT MAX(dup.used_at) FROM details AS dup
            WHERE dup.pkg = details.pkg AND dup.peer = details.peer AND dup.text = details.text
        ) WHERE id IN (SELECT MAX(id) FROM details GROUP BY pkg, peer, text HAVING COUNT(*) > 1)
    """
    const val REMOVE_DUPLICATE_DETAILS = """
        DELETE FROM details WHERE id NOT IN (SELECT MAX(id) FROM details GROUP BY pkg, peer, text)
    """
    const val UNIQUE_DETAILS = """
        CREATE UNIQUE INDEX IF NOT EXISTS idx_details_uniq ON details(pkg, peer, text)
    """
    const val INSERT_FACT_IF_MISSING = """
        INSERT OR IGNORE INTO facts(pkg, peer, k, v, confidence, updated_at, src, last_seen_at)
        VALUES(?,?,?,?,?,?,?,?)
    """
    const val UPDATE_OBSERVED_FACT = """
        UPDATE facts SET v=?, confidence=?, updated_at=?, src=?, last_seen_at=?
        WHERE pkg=? AND peer=? AND k=? AND confidence < 0.99
    """
}
