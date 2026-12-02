plugins { id("org.jetbrains.kotlin.jvm"); id("application") }
kotlin { jvmToolchain(17) }
application { mainClass.set("ye.mersad.rasd.core.SelfTestKt") }
