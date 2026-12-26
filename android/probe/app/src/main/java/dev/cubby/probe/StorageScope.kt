package dev.cubby.probe

import android.content.Context
import android.os.Build
import android.os.Environment
import android.os.storage.StorageManager
import java.io.File
import java.io.IOException

/**
 * Prototype of the product-level filesystem boundary. This guards ordinary
 * file selection and backend paths; it is not a security sandbox against
 * modified Python code.
 */
internal class StorageScope private constructor(
    val publicRoots: List<Root>,
    private val publicDirectories: List<File>,
    val privateDirectory: File,
) {
    data class Root(
        val directory: File,
        val label: String,
        val primary: Boolean,
        val removable: Boolean,
        val state: String,
    )

    data class Decision(
        val allowed: Boolean,
        val canonicalPath: String,
        val reason: String,
    )

    fun evaluate(rawPath: String?): Decision {
        if (rawPath.isNullOrEmpty()) {
            return Decision(false, "", "路径为空")
        }
        val candidate = try {
            File(rawPath).canonicalFile
        } catch (error: IOException) {
            return Decision(false, rawPath, "无法规范化路径：${error.javaClass.simpleName}")
        } catch (error: SecurityException) {
            return Decision(false, rawPath, "无法访问路径：${error.javaClass.simpleName}")
        }
        val canonicalPath = candidate.path

        if (candidate.isWithin(privateDirectory)) {
            return Decision(true, canonicalPath, "应用私有数据目录")
        }
        for (root in publicDirectories) {
            if (!candidate.isWithin(root)) {
                continue
            }
            val relative = root.toPath().relativize(candidate.toPath()).toString()
                .replace(File.separatorChar, '/')
            if (isProtectedRelativePath(relative)) {
                return Decision(false, canonicalPath, "公共存储中的受保护目录")
            }
            return Decision(true, canonicalPath, "公共存储")
        }
        return Decision(false, canonicalPath, "不在允许的存储范围")
    }

    private fun File.isWithin(root: File): Boolean = toPath().startsWith(root.toPath())

    companion object {
        fun create(context: Context): StorageScope {
            val roots = LinkedHashMap<String, Root>()
            val manager = context.getSystemService(StorageManager::class.java)
            if (manager != null && Build.VERSION.SDK_INT >= Build.VERSION_CODES.R) {
                for (volume in manager.storageVolumes) {
                    val state = volume.state
                    if (state != Environment.MEDIA_MOUNTED
                        && state != Environment.MEDIA_MOUNTED_READ_ONLY
                    ) {
                        continue
                    }
                    val directory = volume.directory ?: continue
                    addRoot(
                        roots,
                        directory,
                        volume.getDescription(context),
                        volume.isPrimary,
                        volume.isRemovable,
                        state,
                    )
                }
            }
            if (roots.isEmpty()) {
                addRoot(
                    roots,
                    Environment.getExternalStorageDirectory(),
                    "primary",
                    true,
                    false,
                    Environment.getExternalStorageState(),
                )
            }
            return StorageScope(
                publicRoots = roots.values.toList(),
                publicDirectories = roots.values.map { it.directory },
                privateDirectory = context.dataDir.canonicalOrAbsolute(),
            )
        }

        private fun addRoot(
            roots: MutableMap<String, Root>,
            directory: File,
            label: String,
            primary: Boolean,
            removable: Boolean,
            state: String,
        ) {
            val canonical = directory.canonicalOrAbsolute()
            roots.putIfAbsent(
                canonical.path,
                Root(canonical, label, primary, removable, state),
            )
        }

        private fun File.canonicalOrAbsolute(): File = try {
            canonicalFile
        } catch (_: IOException) {
            absoluteFile
        }

        private fun isProtectedRelativePath(relative: String): Boolean =
            relative == "Android/data" || relative.startsWith("Android/data/") ||
                relative == "Android/obb" || relative.startsWith("Android/obb/") ||
                relative == ".android_secure" || relative.startsWith(".android_secure/")
    }
}
