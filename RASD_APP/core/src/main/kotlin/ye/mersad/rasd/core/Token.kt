package ye.mersad.rasd.core

import java.security.SecureRandom

object Token {
    private const val ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnpqrstuvwxyz23456789"
    fun generate(len: Int = 24): String {
        val r = SecureRandom()
        return String(CharArray(len) { ALPHABET[r.nextInt(ALPHABET.length)] })
    }
}
