// Explicit, read-only Source Sense capture. No dependency on private Shader Graph APIs.
using System;
using System.IO;
using System.Collections.Generic;
using System.Security.Cryptography;
using UnityEditor;
using UnityEngine;
using UnityEngine.Rendering;

namespace CutsceneAI.UnityExtractor
{
    internal static class CedShaderSnapshot
    {
        [Serializable] private sealed class Property
        {
            public string name, kind, texture_sha256;
            public float scalar;
            public bool uv0_color;
        }

        [Serializable] private sealed class Snapshot
        {
            public string kind = "cedx.unity.material.1";
            public string project, unity, package, pipeline, color_space, material_guid, material_sha256;
            public string graph_guid, graph_sha256, graph_text, graph_path, material_path;
            public List<Property> properties = new List<Property>();
            public List<string> dependencies = new List<string>();
            public string[] keywords;
            public List<Color> probes = new List<Color>();
        }

        private static string Hash(string path)
        {
            using (var stream = File.OpenRead(path))
            using (var hash = SHA256.Create())
                return BitConverter.ToString(hash.ComputeHash(stream)).Replace("-", "").ToLowerInvariant();
        }

        // Optional controlled unlit benchmark. Only change a temporary clone.
        private static void Sample(Material source, Snapshot data)
        {
            var previous = RenderTexture.active;
            var rt = RenderTexture.GetTemporary(8, 8, 0, RenderTextureFormat.ARGBFloat,
                                                 RenderTextureReadWrite.Linear);
            var image = new Texture2D(8, 8, TextureFormat.RGBAFloat, false, true);
            var copy = new Material(source);
            try
            {
                foreach (float phase in new float[] { 0f, .25f, .5f, 1f, 1.5f, 2f, 3f })
                {
                    copy.SetFloat("_Phase", phase);
                    RenderTexture.active = rt;
                    GL.Clear(true, true, Color.clear);
                    Graphics.Blit(Texture2D.whiteTexture, rt, copy, 0);
                    RenderTexture.active = rt;
                    image.ReadPixels(new Rect(0, 0, 8, 8), 0, 0);
                    data.probes.Add(image.GetPixel(4, 4));
                }
            }
            finally
            {
                RenderTexture.active = previous;
                RenderTexture.ReleaseTemporary(rt);
                UnityEngine.Object.DestroyImmediate(image);
                UnityEngine.Object.DestroyImmediate(copy);
            }
        }

        [MenuItem("Tools/CutScene Studio/CED-X/Export selected Shader Graph material")]
        private static void Export()
        {
            var mat = Selection.activeObject as Material;
            if (!mat || !mat.shader || EditorUtility.IsDirty(mat))
                throw new InvalidOperationException("Select a saved Shader Graph material.");
            string path = AssetDatabase.GetAssetPath(mat.shader);
            string asset = AssetDatabase.GetAssetPath(mat);
            if (!path.EndsWith(".shadergraph", StringComparison.OrdinalIgnoreCase)
                || !asset.EndsWith(".mat", StringComparison.OrdinalIgnoreCase)
                || !File.Exists(path) || !File.Exists(asset))
                throw new InvalidOperationException("Expected on-disk .mat and .shadergraph assets.");
            var output = EditorUtility.SaveFilePanel("Export CED-X snapshot outside the project",
                Environment.GetFolderPath(Environment.SpecialFolder.MyDocuments), "ced-material", "json");
            if (string.IsNullOrEmpty(output)) return;
            if (Path.GetFullPath(output).StartsWith(Path.GetFullPath(".").TrimEnd(
                    Path.DirectorySeparatorChar) + Path.DirectorySeparatorChar, StringComparison.OrdinalIgnoreCase))
                throw new InvalidOperationException("Choose a folder outside the source project.");
            var pkg = UnityEditor.PackageManager.PackageInfo.FindForAssetPath(
                "Packages/com.unity.shadergraph/package.json");
            var snapshot = new Snapshot {
                project = ExtractorUtilities.ProjectFingerprint(), unity = Application.unityVersion,
                color_space = PlayerSettings.colorSpace.ToString(), package = pkg?.version, pipeline = GraphicsSettings.currentRenderPipeline?.GetType().FullName,
                material_guid = AssetDatabase.AssetPathToGUID(asset), material_sha256 = Hash(asset),
                graph_guid = AssetDatabase.AssetPathToGUID(path), graph_sha256 = Hash(path),
                graph_path = path, material_path = asset, graph_text = File.ReadAllText(path), keywords = mat.shaderKeywords
            };
            foreach (string dep in AssetDatabase.GetDependencies(asset, true))
                snapshot.dependencies.Add(AssetDatabase.AssetPathToGUID(dep));
            for (int i = 0; i < mat.shader.GetPropertyCount(); i++)
            {
                string name = mat.shader.GetPropertyName(i);
                var type = mat.shader.GetPropertyType(i);
                var p = new Property { name = name, kind = type.ToString() };
                if (type == ShaderPropertyType.Float || type == ShaderPropertyType.Range)
                    p.scalar = mat.GetFloat(name);
                if (type == ShaderPropertyType.Texture && mat.GetTexture(name) is Texture2D texture)
                {
                    string file = AssetDatabase.GetAssetPath(texture);
                    var importer = AssetImporter.GetAtPath(file) as TextureImporter;
                    if (File.Exists(file) && importer != null)
                    {
                        p.texture_sha256 = Hash(file);
                        p.uv0_color = importer.sRGBTexture && importer.textureType == TextureImporterType.Default
                            && mat.GetTextureScale(name) == Vector2.one && mat.GetTextureOffset(name) == Vector2.zero;
                    }
                }
                snapshot.properties.Add(p);
            }
            if (mat.HasProperty("_Phase") && PlayerSettings.colorSpace == ColorSpace.Linear)
                Sample(mat, snapshot);
            using (var stream = new FileStream(output, FileMode.CreateNew, FileAccess.Write))
            using (var writer = new StreamWriter(stream))
                writer.Write(JsonUtility.ToJson(snapshot, true));
        }
    }
}
