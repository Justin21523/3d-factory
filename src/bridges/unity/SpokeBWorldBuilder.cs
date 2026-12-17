// SpokeBWorldBuilder.cs (Unity 6000.4.9f1 + glTFast 6.22 + AI Navigation 2.0)
// 真實引擎匯入驗證：把世界的 GLB 資產匯入 Unity（glTFast）、依世界座標擺放、烘焙 NavMesh、
// 統計英雄動畫片段，寫出 JSON 報告。由 scripts/unity_world_import_check.py 以 -executeMethod 呼叫。
// Place under Assets/Editor/.
#if UNITY_EDITOR
using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using Newtonsoft.Json.Linq;
using Unity.AI.Navigation;
using UnityEditor;
using UnityEditor.SceneManagement;
using UnityEngine;
using UnityEngine.AI;

public static class SpokeBWorldBuilder
{
    private static string ArgAfter(string flag)
    {
        var a = Environment.GetCommandLineArgs();
        for (int i = 0; i < a.Length - 1; i++)
        {
            if (a[i] == flag) return a[i + 1];
        }
        return null;
    }

    public static void BuildFromCommandLine()
    {
        string jobPath = ArgAfter("-spokebJob");
        var report = new JObject();
        int exitCode = 0;
        try
        {
            var job = JObject.Parse(File.ReadAllText(jobPath));
            string wid = (string)job["world_id"];
            string reportPath = (string)job["report"];
            string dstDir = "Assets/Worlds/" + wid;
            Directory.CreateDirectory(dstDir);

            var items = (JArray)job["items"];
            foreach (var it in items)
            {
                File.Copy((string)it["glb"], Path.Combine(dstDir, (string)it["name"] + ".glb"), true);
            }
            AssetDatabase.Refresh(ImportAssetOptions.ForceSynchronousImport | ImportAssetOptions.ForceUpdate);

            var scene = EditorSceneManager.NewScene(NewSceneSetup.DefaultGameObjects, NewSceneMode.Single);
            var root = new GameObject(wid);
            var ground = GameObject.CreatePrimitive(PrimitiveType.Plane);
            ground.name = "Ground_240m";
            ground.transform.SetParent(root.transform);
            ground.transform.localScale = new Vector3(24f, 1f, 24f);

            var results = new JArray();
            int imported = 0, failed = 0, totalRenderers = 0, totalClips = 0;
            foreach (var it in items)
            {
                string name = (string)it["name"];
                string path = dstDir + "/" + name + ".glb";
                var entry = new JObject { ["name"] = name, ["role"] = it["role"] };
                var prefab = AssetDatabase.LoadAssetAtPath<GameObject>(path);
                var clips = AssetDatabase.LoadAllAssetsAtPath(path).OfType<AnimationClip>().Where(c => !c.name.StartsWith("__preview__")).ToList();
                entry["animation_clips"] = new JArray(clips.Select(c => c.name));
                totalClips += clips.Count;
                if (prefab == null)
                {
                    entry["ok"] = false;
                    entry["error"] = "LoadAssetAtPath returned null (glTFast import failed)";
                    failed++;
                    results.Add(entry);
                    continue;
                }
                var inst = (GameObject)PrefabUtility.InstantiatePrefab(prefab);
                if (inst == null) inst = UnityEngine.Object.Instantiate(prefab);
                inst.transform.SetParent(root.transform);
                var rends = inst.GetComponentsInChildren<Renderer>(true);
                var meshes = inst.GetComponentsInChildren<MeshFilter>(true).Where(m => m.sharedMesh != null).ToList();
                var skinned = inst.GetComponentsInChildren<SkinnedMeshRenderer>(true);
                totalRenderers += rends.Length;
                // 依目標高度縮放、放到世界座標（three.js 與 Unity 同為 Y-up、右手／左手差在 Z 鏡像）
                if (rends.Length > 0)
                {
                    var b = rends[0].bounds;
                    foreach (var r in rends) b.Encapsulate(r.bounds);
                    float h = Mathf.Max(b.size.y, 1e-4f);
                    float target = it["target_height_m"] != null ? (float)it["target_height_m"] : h;
                    inst.transform.localScale = Vector3.one * (target / h);
                }
                inst.transform.position = new Vector3((float)it["x"], 0f, -(float)it["z"]);
                inst.transform.rotation = Quaternion.Euler(0f, -Mathf.Rad2Deg * (float)(it["yaw"] ?? 0f), 0f);
                if ((bool?)it["static_obstacle"] ?? false)
                {
                    foreach (var mf in meshes)
                    {
                        if (mf.GetComponent<MeshCollider>() == null) mf.gameObject.AddComponent<MeshCollider>().sharedMesh = mf.sharedMesh;
                    }
                }
                entry["ok"] = true;
                entry["renderers"] = rends.Length;
                entry["skinned_renderers"] = skinned.Length;
                entry["bones"] = skinned.Length > 0 ? skinned[0].bones.Length : 0;
                entry["materials"] = rends.SelectMany(r => r.sharedMaterials).Where(m => m != null).Select(m => m.shader != null ? m.shader.name : "null").Distinct().Count();
                entry["has_textures"] = rends.SelectMany(r => r.sharedMaterials).Where(m => m != null).Any(m => m.mainTexture != null || m.GetTexturePropertyNames().Any(t => m.GetTexture(t) != null));
                imported++;
                results.Add(entry);
            }

            var surf = root.AddComponent<NavMeshSurface>();
            surf.collectObjects = CollectObjects.Children;
            surf.useGeometry = NavMeshCollectGeometry.PhysicsColliders;
            surf.BuildNavMesh();
            var tri = NavMesh.CalculateTriangulation();

            string scenePath = dstDir + "/" + wid + ".unity";
            EditorSceneManager.SaveScene(scene, scenePath);

            report["ok"] = failed == 0 && imported > 0 && tri.indices.Length > 0;
            report["world_id"] = wid;
            report["unity_version"] = Application.unityVersion;
            report["gltfast_package"] = UnityEditor.PackageManager.PackageInfo.FindForAssembly(typeof(GLTFast.GltfImport).Assembly)?.version;
            report["imported"] = imported;
            report["failed"] = failed;
            report["renderers"] = totalRenderers;
            report["animation_clips_total"] = totalClips;
            report["navmesh_vertices"] = tri.vertices.Length;
            report["navmesh_triangles"] = tri.indices.Length / 3;
            report["scene"] = scenePath;
            report["items"] = results;
            File.WriteAllText(reportPath, report.ToString());
            exitCode = (bool)report["ok"] ? 0 : 2;
        }
        catch (Exception e)
        {
            report["ok"] = false;
            report["exception"] = e.ToString();
            try { File.WriteAllText(ArgAfter("-spokebReport") ?? "/tmp/spokeb_unity_report.json", report.ToString()); } catch { }
            exitCode = 3;
        }
        EditorApplication.Exit(exitCode);
    }
}
#endif
