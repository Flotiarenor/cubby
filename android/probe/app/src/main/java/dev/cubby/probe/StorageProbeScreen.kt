package dev.cubby.probe

import android.content.Context
import android.content.Intent
import android.graphics.Typeface
import android.net.Uri
import android.os.Build
import android.os.Environment
import android.provider.Settings
import android.util.TypedValue
import android.view.ViewGroup
import android.widget.Button
import android.widget.LinearLayout
import android.widget.ScrollView
import android.widget.TextView
import java.io.File
import java.io.FileInputStream
import java.io.FileOutputStream
import java.nio.charset.StandardCharsets

/** Native-only diagnostic screen for the first storage-boundary experiment. */
internal class StorageProbeScreen(private val host: Context) : ScrollView(host) {
    private val report = StringBuilder()

    init {
        val content = LinearLayout(host).apply {
            orientation = LinearLayout.VERTICAL
            val padding = dp(20)
            setPadding(padding, padding, padding, padding)
        }
        addView(
            content,
            ViewGroup.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT,
                ViewGroup.LayoutParams.WRAP_CONTENT,
            ),
        )
        isFillViewport = true
        setBackgroundColor(0xFFF7F7F7.toInt())

        collectReport()

        content.addView(
            TextView(host).apply {
                text = report.toString()
                setTextSize(TypedValue.COMPLEX_UNIT_SP, 12f)
                typeface = Typeface.MONOSPACE
                setTextIsSelectable(true)
            },
        )

        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.R
            && !Environment.isExternalStorageManager()
        ) {
            content.addView(
                Button(host).apply {
                    text = "打开所有文件访问权限设置"
                    setOnClickListener {
                        host.startActivity(
                            Intent(
                                Settings.ACTION_MANAGE_APP_ALL_FILES_ACCESS_PERMISSION,
                                Uri.parse("package:${host.packageName}"),
                            ),
                        )
                    }
                },
            )
        }
    }

    private fun collectReport() {
        val scope = StorageScope.create(host)
        line("Cubby Android storage probe")
        line("package: ${host.packageName}")
        line("Android SDK: ${Build.VERSION.SDK_INT}")
        line("all-files access: ${allFilesAccess()}")
        line("app data dir: ${host.dataDir.absolutePath}")
        line("")
        line("Public storage roots:")
        for (root in scope.publicRoots) {
            line(
                "  ${root.directory.path} | ${root.label}" +
                    " | primary=${root.primary} removable=${root.removable}" +
                    " state=${root.state}",
            )
        }
        line("Private data root (internal only):")
        line("  ${scope.privateDirectory.path}")
        line("")
        line("Path policy:")
        check(scope, "  allowed sample       ", samplePath())
        check(scope, "  /sdcard alias        ", "/sdcard/Documents/CubbyProbe/sample.txt")
        check(scope, "  parent via ..        ", "/sdcard/Documents/../Documents/CubbyProbe/sample.txt")
        check(scope, "  protected Android/   ", "/sdcard/Android/data/dev.cubby.probe")
        check(scope, "  root                 ", "/")
        check(scope, "  /data                ", "/data")
        check(scope, "  /sdcard              ", "/sdcard")
        check(scope, "  private data         ", File(host.dataDir, "files/probe.txt").path)
        check(scope, "  private escape       ", File(host.dataDir, "files/../../other").path)
        line("")
        line("Filesystem checks as this app UID:")
        testPublicFile()
        testPrivateFile()
        line("")
        line("OS-visible probes (no directory contents are read):")
        probeExists("/")
        probeExists("/sdcard")
        probeExists("/data")
        probeExists("/data/data")
        persistReport()
    }

    private fun persistReport() {
        val target = File(host.filesDir, "storage-report.txt")
        try {
            FileOutputStream(target).use { output ->
                output.write(report.toString().toByteArray(StandardCharsets.UTF_8))
            }
        } catch (error: Exception) {
            line("Failed to persist report: ${error.javaClass.simpleName}")
        }
    }

    private fun check(scope: StorageScope, label: String, path: String) {
        val decision = scope.evaluate(path)
        line("$label | ${if (decision.allowed) "ALLOW" else "DENY"} | ${decision.reason}")
        line("    input:     $path")
        line("    canonical: ${decision.canonicalPath}")
    }

    private fun testPublicFile() {
        val sample = File(samplePath())
        line("  sample path: ${sample.path}")
        if (!sample.exists()) {
            line("  sample read: MISSING (push Documents/CubbyProbe/sample.txt first)")
        } else {
            line("  sample read: ${readSmallFile(sample)}")
        }
        val marker = File(sample.parentFile, "app-write.txt")
        try {
            FileOutputStream(marker).use { output ->
                output.write("written by ${host.packageName}".toByteArray(StandardCharsets.UTF_8))
            }
            line("  app write: OK (${marker.path})")
        } catch (error: Exception) {
            line("  app write: FAIL (${error.javaClass.simpleName}: ${error.message})")
        }
    }

    private fun testPrivateFile() {
        val marker = File(host.filesDir, "probe.txt")
        try {
            FileOutputStream(marker).use { output ->
                output.write("private data ok".toByteArray(StandardCharsets.UTF_8))
            }
            line("  private write: OK")
            line("  private read: ${readSmallFile(marker)}")
        } catch (error: Exception) {
            line("  private access: FAIL (${error.javaClass.simpleName}: ${error.message})")
        }
    }

    private fun probeExists(path: String) {
        val file = File(path)
        val canonical = try {
            file.canonicalPath
        } catch (error: Exception) {
            "<canonical failed: ${error.javaClass.simpleName}>"
        }
        val canList = file.list() != null
        line(
            "  $path | exists=${file.exists()} canRead=${file.canRead()}" +
                " canList=$canList | canonical=$canonical",
        )
    }

    private fun samplePath(): String {
        val roots = StorageScope.create(host).publicRoots
        val root = roots.firstOrNull()?.directory ?: Environment.getExternalStorageDirectory()
        return File(root, "Documents/CubbyProbe/sample.txt").path
    }

    private fun readSmallFile(file: File): String {
        val buffer = ByteArray(256)
        return try {
            FileInputStream(file).use { input ->
                val count = input.read(buffer)
                if (count <= 0) {
                    "OK (empty)"
                } else {
                    "OK (${String(buffer, 0, count, StandardCharsets.UTF_8).trim()})"
                }
            }
        } catch (error: Exception) {
            "FAIL (${error.javaClass.simpleName}: ${error.message})"
        }
    }

    private fun allFilesAccess(): Boolean =
        Build.VERSION.SDK_INT < Build.VERSION_CODES.R || Environment.isExternalStorageManager()

    private fun line(text: String) {
        report.append(text).append('\n')
    }

    private fun dp(value: Int): Int =
        (value * resources.displayMetrics.density).toInt().coerceAtLeast(1)
}
