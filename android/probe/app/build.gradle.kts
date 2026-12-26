plugins {
    id("com.android.application")
    id("com.chaquo.python")
}

val cubbyBuildPython = providers.gradleProperty("cubbyBuildPython").getOrElse("python")

android {
    namespace = "dev.cubby.probe"
    compileSdk = 34
    buildToolsVersion = "37.0.0"

    defaultConfig {
        applicationId = "dev.cubby.probe"
        minSdk = 26
        targetSdk = 34
        versionCode = 1
        versionName = "0.2.0"

        ndk {
            abiFilters += listOf("arm64-v8a", "x86_64")
        }
    }

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }

    buildTypes {
        debug {
            isMinifyEnabled = false
        }
    }

    sourceSets.getByName("main") {
        // 由 native/image-ffi/build_android.py 生成，native/bin 不入库。
        jniLibs.srcDir(rootProject.projectDir.resolve("../../native/bin/android").canonicalPath)
    }

    packaging {
        jniLibs {
            // Python ctypes 需要真实文件路径；不把原生库留在 APK 内映射。
            useLegacyPackaging = true
        }
    }
}

chaquopy {
    defaultConfig {
        version = "3.15"
        buildPython(cubbyBuildPython)
        pip {
            install("Flask==3.1.3")
            install("requests==2.34.2")
        }
    }
}

dependencies {
    implementation("androidx.core:core-ktx:1.13.1")
    implementation("androidx.appcompat:appcompat:1.7.0")
    implementation("com.google.android.material:material:1.12.0")
    implementation("androidx.webkit:webkit:1.11.0")
}
