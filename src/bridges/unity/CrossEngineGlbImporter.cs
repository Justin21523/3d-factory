// CrossEngineGlbImporter.cs (Unity 6000.4.9f1 + glTFast 6.x)
// Place under Assets/Editor/ in Unity projects.
#if UNITY_EDITOR
using System;
using System.IO;
using System.Text;
using UnityEditor;
using UnityEditor.AssetImporters;
using UnityEngine;

[ScriptedImporter(version: 2, exts: null, overrideExts: new[] { "glb" })]
public class CrossEngineGlbImporter : ScriptedImporter
{
    public bool fixGltfastTangentBug63 = true;

    public override void OnImportAsset(AssetImportContext ctx)
    {
        // 1. Reflectively delegate to internal GLTFast.Editor.GltfImporter for geometry & PBR materials
        ScriptedImporter inner = null;
        foreach (var t in TypeCache.GetTypesDerivedFrom<ScriptedImporter>())
        {
            if (t.FullName == "GLTFast.Editor.GltfImporter")
            {
                inner = (ScriptedImporter)Activator.CreateInstance(t, nonPublic: true);
                break;
            }
        }
        if (inner == null)
        {
            Debug.LogError("[CrossEngineGlbImporter] com.unity.cloud.gltfast (GLTFast.Editor.GltfImporter) is missing.");
            return;
        }
        inner.OnImportAsset(ctx);

        // 2. Parse GLB embedded JSON chunk (12-byte GLB header + 8-byte chunk header) for custom extras
        string gltfJson = ExtractGlbJsonChunk(ctx.assetPath);
        var root = ctx.mainObject as GameObject;
        if (root == null) return;

        foreach (var mf in root.GetComponentsInChildren<MeshFilter>(true))
        {
            if (fixGltfastTangentBug63 && mf.sharedMesh != null && mf.sharedMesh.tangents.Length > 0)
            {
                var tangents = mf.sharedMesh.tangents;
                for (int i = 0; i < tangents.Length; i++)
                {
                    tangents[i] = new Vector4(-tangents[i].x, tangents[i].y, -tangents[i].z, -tangents[i].w);
                }
                mf.sharedMesh.tangents = tangents;
            }
            ApplyColliderSuffix(mf.gameObject, mf.sharedMesh);
        }

        _ = gltfJson;
    }

    private static string ExtractGlbJsonChunk(string path)
    {
        byte[] bytes = File.ReadAllBytes(path);
        if (bytes.Length < 20 || BitConverter.ToUInt32(bytes, 0) != 0x46546C67)
        {
            return string.Empty;
        }
        int jsonLen = (int)BitConverter.ToUInt32(bytes, 12);
        return (jsonLen > 0 && 20 + jsonLen <= bytes.Length)
            ? Encoding.UTF8.GetString(bytes, 20, jsonLen)
            : string.Empty;
    }

    private static void ApplyColliderSuffix(GameObject go, Mesh mesh)
    {
        string n = go.name;
        bool hideVisual = n.EndsWith("-colonly", StringComparison.Ordinal)
            || n.EndsWith("-convcolonly", StringComparison.Ordinal)
            || n.EndsWith("-boxcolonly", StringComparison.Ordinal);

        if (n.EndsWith("-boxcolonly", StringComparison.Ordinal) && mesh != null)
        {
            var box = go.AddComponent<BoxCollider>();
            box.center = mesh.bounds.center;
            box.size = mesh.bounds.size;
        }
        else if (n.EndsWith("-convcol", StringComparison.Ordinal) || n.EndsWith("-convcolonly", StringComparison.Ordinal))
        {
            var mc = go.AddComponent<MeshCollider>();
            mc.sharedMesh = mesh;
            mc.convex = true;
        }
        else if (n.EndsWith("-col", StringComparison.Ordinal) || n.EndsWith("-colonly", StringComparison.Ordinal))
        {
            var mc = go.AddComponent<MeshCollider>();
            mc.sharedMesh = mesh;
            mc.convex = false;
        }

        if (hideVisual)
        {
            if (go.TryGetComponent<MeshRenderer>(out var mr)) DestroyImmediate(mr);
            if (go.TryGetComponent<MeshFilter>(out var mf)) DestroyImmediate(mf);
        }
    }
}
#endif
