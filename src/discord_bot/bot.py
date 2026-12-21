#!/usr/bin/env python3
"""3D Factory Whitelisted Discord Bot (P2-5B-fix).

Install dependencies into project-local venv (never touch global system packages):
  python3 -m venv .venv-bot
  .venv-bot/bin/pip install -r config/requirements-bot.txt

Configure secrets in config/discord_bot.env (copied from config/discord_bot.env.example).
Never commit real tokens to Git.
"""
import asyncio
import os
import sys
import uuid
from typing import Any, Literal, Optional

try:
    import discord  # type: ignore
    from discord import app_commands  # type: ignore
except ImportError:
    discord = None  # type: ignore
    app_commands = None  # type: ignore

REPO_ROOT = os.path.realpath(os.path.join(os.path.dirname(os.path.realpath(__file__)), "..", ".."))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from src.asset_factory.dag_orchestrator import DEFAULT_ARTIFACTS_ROOT, run_asset_dag
from src.discord_bot import heavy_job
from src.discord_bot.handlers import (
    OWNER_USER_ID,
    handle_animate,
    handle_chat_message,
    handle_diagnose,
    handle_export,
    handle_export_stl,
    handle_face_vrm,
    handle_gen3d,
    handle_gen_kit,
    handle_gen_world,
    handle_mocap,
    handle_qc,
    handle_repair,
    handle_rig_qa,
    handle_search,
    handle_spellcast,
    handle_status,
    handle_variant,
    is_authorized,
    parse_allowed_user_ids,
    untrusted_reasons,
)

MAIN_GUILD_ID = 1419056518388519054   # M18-W2-P2c: slash commands are guild-scoped to the main server, never global
# old name -> new unique name (every command of this bot carries the 3d- prefix, except gen3d which is already unique)
RENAMES = {"status": "3d-status", "qc": "3d-qc", "export": "3d-export", "animate": "3d-animate", "spellcast": "3d-spellcast",
           "search": "3d-search", "export_vrm": "3d-vrm", "mocap": "3d-mocap", "variant": "3d-variant", "export_stl": "3d-stl",
           "diagnose": "3d-diagnose", "repair": "3d-repair", "rig_qa": "3d-rig-qa", "gen_kit": "3d-kit", "gen_world": "3d-world"}

ARTIFACTS_ROOT = os.path.realpath(os.environ.get("FACTORY_ARTIFACTS_ROOT", DEFAULT_ARTIFACTS_ROOT))
DISCORD_UPLOAD_DIR = os.path.join(ARTIFACTS_ROOT, "uploads", "discord")

CategoryLiteral = Literal[
    "prop",
    "hero",
    "modular",
    "character",
    "npc",
    "creature",
    "weapon",
    "clothing",
    "environment",
    "vehicle",
    "custom",
]
ProfileLiteral = Literal["personal_unrestricted", "commercial_clean", "research"]
EngineLiteral = Literal["godot", "unity", "threejs"]
MeshEngineLiteral = Literal["trellis32", "pixal3d", "pixal3d_mv", "partcrafter", "holopart", "hunyuan21", "hunyuan2mv", "partpacker", "direct3d_s2"]
TexSizeLiteral = Literal[512, 1024, 2048]
VariantStyleLiteral = Literal["snow", "moss", "battle_damaged"]


def build_discord_bot() -> Any:
    if discord is None or app_commands is None:
        raise RuntimeError(
            "discord.py is not installed. Create a project-local venv:\n"
            "  python3 -m venv .venv-bot && .venv-bot/bin/pip install -r config/requirements-bot.txt"
        )

    allowed_ids = parse_allowed_user_ids() & frozenset({OWNER_USER_ID})   # P2c: identity lock, only the owner can ever pass
    if not allowed_ids:
        raise RuntimeError("DISCORD_ALLOWED_USER_IDS must contain the owner's numeric User ID")

    intents = discord.Intents.default()
    intents.message_content = True
    client = discord.Client(intents=intents)
    tree = app_commands.CommandTree(client)

    def _allowed(interaction: discord.Interaction) -> bool:
        """Server-side identity check in EVERY handler (default_member_permissions is only a UI hint): owner id from the event, never from text."""
        return is_authorized(interaction.user.id, is_bot=bool(interaction.user.bot), allowed_ids=allowed_ids)

    async def _heavy_call(handler: str, kwargs: dict) -> dict:
        """Run a whitelisted heavy handler as its own transient service under ai.slice (not in this 700M cgroup)."""
        lz = await asyncio.to_thread(heavy_job.launch_call, handler, kwargs, ARTIFACTS_ROOT)
        if not lz.get("ok"):
            return {"ok": False, "error": lz.get("message"), "refused": lz.get("reason")}
        out = await heavy_job.wait_result(lz["job_id"], ARTIFACTS_ROOT) or {}
        inner = out.get("result") or {}
        return inner if inner else {"ok": False, "error": out.get("last_error") or out.get("status")}

    class RepairActionView(discord.ui.View):
        def __init__(self, asset_id: str) -> None:
            super().__init__(timeout=None)
            btn_repair = discord.ui.Button(
                label="One-Click Auto Repair",
                style=discord.ButtonStyle.primary,
                custom_id=f"doc:repair:{asset_id}"[:100],
            )
            btn_rig = discord.ui.Button(
                label="Rig & Motion QA",
                style=discord.ButtonStyle.secondary,
                custom_id=f"doc:rig_qa:{asset_id}"[:100],
            )

            async def _on_repair(inter: discord.Interaction) -> None:
                if not _allowed(inter):
                    return
                await inter.response.defer(thinking=True)
                r = await asyncio.to_thread(
                    handle_repair,
                    user_id=inter.user.id,
                    is_bot=bool(inter.user.bot),
                    allowed_ids=allowed_ids,
                    asset_id=asset_id,
                    artifacts_root=ARTIFACTS_ROOT,
                )
                await inter.followup.send(f"Auto-Repair `{asset_id}`: `tier1_passed={r.get('tier1_passed')}`")

            async def _on_rig_qa(inter: discord.Interaction) -> None:
                if not _allowed(inter):
                    return
                await inter.response.defer(thinking=True)
                r = await asyncio.to_thread(
                    handle_rig_qa,
                    user_id=inter.user.id,
                    is_bot=bool(inter.user.bot),
                    allowed_ids=allowed_ids,
                    asset_id=asset_id,
                    artifacts_root=ARTIFACTS_ROOT,
                )
                await inter.followup.send(f"Rig QA `{asset_id}`: `bones={r.get('bone_count')}`, `clips={r.get('clip_count')}`")

            btn_repair.callback = _on_repair
            btn_rig.callback = _on_rig_qa
            self.add_item(btn_repair)
            self.add_item(btn_rig)

    @tree.command(name="gen3d", description="Generate a 3D asset via Spoke B DAG pipeline")
    @app_commands.describe(
        prompt="Text prompt describing the 3D asset",
        category="Asset type preset (prop, character, npc, environment, weapon, custom, etc.)",
        custom_type="Optional custom asset type label (used when category=custom)",
        profile="personal_unrestricted (default), commercial_clean, or research",
        mesh_engine="Optional explicit mesh generation engine",
        target_tris="Optional target triangle budget",
        tex_size="Texture resolution (512 / 1024 / 2048)",
        seed="Deterministic random seed",
        part_split="Enable PartCrafter multi-part generation",
        enable_rigging="Enable M12d hero auto-rigging (hero/character/npc)",
        motion_prompt="Optional motion prompt for hero animation",
        image="Optional single reference image (alias for front view)",
        image_front="Optional Front orthographic reference image",
        image_back="Optional Back orthographic reference image",
        image_left="Optional Left orthographic reference image",
        image_right="Optional Right orthographic reference image",
    )
    async def cmd_gen3d(
        interaction: discord.Interaction,
        prompt: str,
        category: CategoryLiteral = "prop",
        custom_type: Optional[str] = None,
        profile: ProfileLiteral = "personal_unrestricted",
        mesh_engine: Optional[MeshEngineLiteral] = None,
        target_tris: Optional[int] = None,
        tex_size: TexSizeLiteral = 1024,
        seed: int = 42,
        part_split: bool = False,
        enable_rigging: bool = False,
        motion_prompt: Optional[str] = None,
        image: Optional[discord.Attachment] = None,
        image_front: Optional[discord.Attachment] = None,
        image_back: Optional[discord.Attachment] = None,
        image_left: Optional[discord.Attachment] = None,
        image_right: Optional[discord.Attachment] = None,
    ) -> None:
        if not _allowed(interaction):
            return

        await interaction.response.defer(thinking=True)
        refs: list[str] = []
        os.makedirs(DISCORD_UPLOAD_DIR, exist_ok=True)
        for view_name, att in (
            ("front", image_front or image),
            ("back", image_back),
            ("left", image_left),
            ("right", image_right),
        ):
            if att is not None:
                ext = os.path.splitext(att.filename or "ref.png")[1].lower() or ".png"
                dst = os.path.join(DISCORD_UPLOAD_DIR, f"{uuid.uuid4().hex[:8]}_{view_name}{ext}")
                await att.save(dst)
                refs.append(dst)

        res = handle_gen3d(
            user_id=interaction.user.id,
            is_bot=bool(interaction.user.bot),
            allowed_ids=allowed_ids,
            prompt=prompt,
            reference_images=refs or None,
            category=category,
            custom_type=custom_type or "",
            profile=profile,
            mesh_engine=mesh_engine,
            target_tris=target_tris or 0,
            tex_size=int(tex_size),
            part_split=part_split,
            enable_rigging=enable_rigging,
            motion_prompt=motion_prompt or "",
            artifacts_root=ARTIFACTS_ROOT,
            auto_run=False,
        )
        if not res.get("ok"):
            await interaction.followup.send(f"建單失敗：{res.get('error')}")
            return

        job_id = res["job_id"]
        asset_id = res["asset_id"]
        disp_type = res.get("asset_type") or category
        await interaction.followup.send(
            f"已入列 3D 任務 `{job_id}`（資產 `{asset_id}`，類型 `{disp_type}`，參考圖 `{len(refs)}` 張，模式 `{profile}`）。完成後將回傳結果與 6 視角 QC 拼圖。"
        )

        # P2c: the DAG runs as transient service 3d-job-<id> under ai.slice (gpu-lease inside the dispatcher); exam mode and a second heavy job are refused here
        lz = await asyncio.to_thread(heavy_job.launch, job_id, ARTIFACTS_ROOT)
        if not lz.get("ok"):
            await interaction.followup.send(f"{lz.get('message')}（任務 `{job_id}` 已建立但未啟動）")
            return
        final_state = await heavy_job.wait_result(job_id, ARTIFACTS_ROOT) or {}
        status = final_state.get("status", "UNKNOWN")
        embed = discord.Embed(
            title=f"3D Asset: {asset_id} ({status})",
            description=f"Job ID: `{job_id}`\nProfile: `{profile}`\nCategory: `{category}`",
            color=0x36B37E if status == "PUBLISHED" else 0xFF5630,
        )
        out_dir = final_state.get("published_dir") or final_state.get("staging_dir") or ""
        if out_dir:
            embed.add_field(name="Path", value=f"`{out_dir}`", inline=False)
        if final_state.get("last_error"):
            embed.add_field(name="Error", value=str(final_state["last_error"])[:900], inline=False)

        sheet_path = os.path.join(out_dir, "qc_sheet.jpg") if out_dir else ""
        mp4_path = os.path.join(out_dir, "preview.mp4") if out_dir else ""
        files_to_send = []
        if sheet_path and os.path.isfile(sheet_path):
            files_to_send.append(discord.File(sheet_path, filename="qc_sheet.jpg"))
        if mp4_path and os.path.isfile(mp4_path):
            files_to_send.append(discord.File(mp4_path, filename="preview.mp4"))
        if files_to_send:
            await interaction.channel.send(embed=embed, files=files_to_send)
        else:
            await interaction.channel.send(embed=embed)

    @tree.command(name="3d-status", description="Show recent 3D jobs and gpu-lease status")
    async def cmd_status(interaction: discord.Interaction, job_id: Optional[str] = None) -> None:
        if not _allowed(interaction):
            return
        res = handle_status(
            user_id=interaction.user.id,
            is_bot=bool(interaction.user.bot),
            allowed_ids=allowed_ids,
            job_id=job_id,
            artifacts_root=ARTIFACTS_ROOT,
        )
        if not res.get("ok"):
            await interaction.response.send_message(f"查詢失敗：{res.get('error')}", ephemeral=True)
            return
        if job_id:
            j = res["job"]
            await interaction.response.send_message(
                f"`{j.get('job_id')}`｜狀態：`{j.get('status')}`｜面數：`{res.get('tier1_tris')}`｜Tier-1：`{res.get('tier1_passed')}`｜Tier-2：`{res.get('tier2_passed')}`"
            )
            return
        lines = [f"- `{j['asset_id']}` (`{j['status']}`, {j['category']})" for j in res["jobs"]]
        msg = "**Recent 3D Jobs**\n" + ("\n".join(lines) or "無任務") + f"\n\n**gpu-lease**\n`{res['gpu_lease']}`"
        await interaction.response.send_message(msg)

    @tree.command(name="3d-qc", description="Show Tier-1/Tier-2 QC report and 6-view sheet for an asset")
    async def cmd_qc(interaction: discord.Interaction, asset_id: str) -> None:
        if not _allowed(interaction):
            return
        res = handle_qc(
            user_id=interaction.user.id,
            is_bot=bool(interaction.user.bot),
            allowed_ids=allowed_ids,
            asset_id=asset_id,
            artifacts_root=ARTIFACTS_ROOT,
        )
        if not res.get("ok"):
            await interaction.response.send_message(f"查無資產：{res.get('error')}", ephemeral=True)
            return
        t1 = res.get("tier1") or {}
        t2 = res.get("tier2") or {}
        embed = discord.Embed(
            title=f"QC Report: {res['asset_id']} ({res['status']})",
            description=(
                f"Tier-1: `{'PASS' if t1.get('passed') else 'N/A'}` (tris: `{t1.get('total_tris')}`)\n"
                f"Tier-2: `{'PASS' if t2.get('overall_pass') else 'N/A'}` (model: `{t2.get('model')}`)"
            ),
            color=0x4C9AFF,
        )
        sheet = res.get("qc_sheet_path")
        if sheet and os.path.isfile(sheet):
            await interaction.response.send_message(embed=embed, file=discord.File(sheet, filename="qc_sheet.jpg"))
        else:
            await interaction.response.send_message(embed=embed)

    @tree.command(name="3d-export", description="Export a published 3D asset to godot / unity / threejs")
    async def cmd_export(interaction: discord.Interaction, asset_id: str, engine: EngineLiteral = "godot") -> None:
        if not _allowed(interaction):
            return
        res = handle_export(
            user_id=interaction.user.id,
            is_bot=bool(interaction.user.bot),
            allowed_ids=allowed_ids,
            asset_id=asset_id,
            engine=engine,
            artifacts_root=ARTIFACTS_ROOT,
        )
        if not res.get("ok"):
            await interaction.response.send_message(f"匯出失敗：{res.get('error')}", ephemeral=True)
            return
        await interaction.response.send_message(
            f"已匯出 `{asset_id}` 至 `{res['engine']}`：`{res['destination_path']}`\n備註：{res['import_note']}"
        )

    @tree.command(name="3d-animate", description="Generate and attach a motion clip to a rigged hero asset")
    async def cmd_animate(interaction: discord.Interaction, asset_id: str, motion_prompt: str) -> None:
        if not _allowed(interaction):
            return
        await interaction.response.defer(thinking=True)
        res = await _heavy_call("handle_animate", {"asset_id": asset_id, "motion_prompt": motion_prompt})
        if not res.get("ok"):
            await interaction.followup.send(f"動作生成失敗：{res.get('error') or res.get('stderr_tail', '')[:400]}")
            return
        msg = f"已完成 `{asset_id}` 動作 `{motion_prompt}`：`{res.get('out_glb')}`"
        out_glb = res.get("out_glb") or ""
        mp4 = os.path.join(os.path.dirname(out_glb), "preview.mp4") if out_glb else ""
        if mp4 and os.path.isfile(mp4):
            await interaction.followup.send(msg, file=discord.File(mp4, filename="preview.mp4"))
        else:
            await interaction.followup.send(msg)

    @tree.command(name="3d-spellcast", description="List Spellcast3D exports or relay-import one into Spoke B")
    async def cmd_spellcast(
        interaction: discord.Interaction,
        rel_path: Optional[str] = None,
        category: CategoryLiteral = "prop",
        enable_rigging: bool = False,
        run_retopo_bake: bool = True,
    ) -> None:
        if not _allowed(interaction):
            return
        res = handle_spellcast(
            user_id=interaction.user.id,
            is_bot=bool(interaction.user.bot),
            allowed_ids=allowed_ids,
            rel_path=rel_path,
            category=category,
            enable_rigging=enable_rigging,
            run_retopo_bake=run_retopo_bake,
            artifacts_root=ARTIFACTS_ROOT,
            auto_run=False,
        )
        if not res.get("ok"):
            await interaction.response.send_message(f"Spellcast 操作失敗：{res.get('error')}", ephemeral=True)
            return
        if not rel_path:
            files = res.get("files") or res.get("exports") or []
            online = "ONLINE" if res.get("sidecar_online") else "OFFLINE"
            lines = [f"- `{f['rel_path']}` ({f.get('size_bytes', 0)} B)" for f in files[:15]]
            await interaction.response.send_message(
                f"**Spellcast3D Exports** (Sidecar `{online}` @ `{res.get('sidecar_url', 'http://127.0.0.1:8795')}`)\n"
                + ("\n".join(lines) or "目錄目前無檔案")
            )
            return
        await interaction.response.send_message(
            f"已從 Spellcast3D 接力入列：`{res['job_id']}`（資產 `{res['asset_id']}`，類型 `{res.get('asset_type', category)}`）"
        )

    @tree.command(name="3d-search", description="Semantic search across local 3D asset RAG store (M-F)")
    @app_commands.describe(
        query="Search query (e.g. treasure chest, rigged hero)",
        category="Optional category filter",
        max_tris="Optional max triangle budget",
        rigged_only="Only return rigged assets",
        top_k="Maximum results (default 5)",
    )
    async def cmd_search(
        interaction: discord.Interaction,
        query: str,
        category: Optional[CategoryLiteral] = None,
        max_tris: Optional[int] = None,
        rigged_only: bool = False,
        top_k: int = 5,
    ) -> None:
        if not _allowed(interaction):
            return
        await interaction.response.defer(thinking=True)
        res = await asyncio.to_thread(
            handle_search,
            user_id=interaction.user.id,
            is_bot=bool(interaction.user.bot),
            allowed_ids=allowed_ids,
            query=query,
            category=category,
            max_tris=max_tris,
            rigged_only=rigged_only,
            top_k=top_k,
        )
        if not res.get("ok"):
            await interaction.followup.send(f"檢索失敗：{res.get('error')}")
            return
        hits = res.get("hits") or res.get("results") or []
        lines = [
            f"- `{h.get('asset_id')}` ({h.get('category')}, {h.get('tris', '-')} tris, score `{h.get('score', 0):.2f}`)"
            for h in hits[:10]
        ]
        await interaction.followup.send(
            f"**3D Asset Search**: `{query}`（命中 {len(hits)} 筆）\n" + ("\n".join(lines) or "無符合資產")
        )

    @tree.command(name="3d-vrm", description="Inject ARKit 52 blendshapes and export VRM 1.0 + expression sheet (M-A)")
    async def cmd_export_vrm(interaction: discord.Interaction, asset_id: str) -> None:
        if not _allowed(interaction):
            return
        await interaction.response.defer(thinking=True)
        res = await asyncio.to_thread(
            handle_face_vrm,
            user_id=interaction.user.id,
            is_bot=bool(interaction.user.bot),
            allowed_ids=allowed_ids,
            asset_id=asset_id,
            artifacts_root=ARTIFACTS_ROOT,
        )
        if not res.get("ok"):
            await interaction.followup.send(f"VRM 匯出失敗：{res.get('error')}")
            return
        vrm_path = res.get("vrm_path", "")
        sheet_path = res.get("expression_sheet_path", "")
        vrm_meta = res.get("vrm") or {}
        inj_meta = res.get("injection") or {}
        msg = (
            f"已完成 `{asset_id}` ARKit 52（{inj_meta.get('shape_key_count', 52)} 鍵）與 VRM 1.0 匯出：\n"
            f"- `.vrm`: `{vrm_path}`（Humanoid 骨骼：`{vrm_meta.get('humanoid_bones_mapped', 0)}`）"
        )
        if sheet_path and os.path.isfile(sheet_path):
            await interaction.followup.send(msg, file=discord.File(sheet_path, filename="expression_sheet.jpg"))
        else:
            await interaction.followup.send(msg)

    @tree.command(name="3d-mocap", description="Extract 3D motion from a video clip via GVHMR and merge into NLA (M-B)")
    async def cmd_mocap(
        interaction: discord.Interaction,
        asset_id: str,
        video: discord.Attachment,
        clip_name: str = "mocap_clip",
    ) -> None:
        if not _allowed(interaction):
            return
        await interaction.response.defer(thinking=True)
        os.makedirs(DISCORD_UPLOAD_DIR, exist_ok=True)
        ext = os.path.splitext(video.filename or "clip.mp4")[1].lower() or ".mp4"
        dst = os.path.join(DISCORD_UPLOAD_DIR, f"{uuid.uuid4().hex[:8]}{ext}")
        await video.save(dst)

        res = await _heavy_call("handle_mocap", {"asset_id": asset_id, "video_path": dst, "clip_name": clip_name})
        if not res.get("ok"):
            await interaction.followup.send(f"影片動捕失敗：{res.get('error') or res.get('stderr_tail', '')[:400]}")
            return
        msg = f"已完成 `{asset_id}` 影片反推 3D 動作 `{clip_name}`：`{res.get('out_glb')}`"
        mp4 = res.get("preview_mp4") or ""
        if mp4 and os.path.isfile(mp4):
            await interaction.followup.send(msg, file=discord.File(mp4, filename="preview.mp4"))
        else:
            await interaction.followup.send(msg)

    @tree.command(name="3d-variant", description="Build a snow/moss/battle_damaged PBR material variant (M-E)")
    async def cmd_variant(
        interaction: discord.Interaction,
        asset_id: str,
        style: VariantStyleLiteral = "snow",
    ) -> None:
        if not _allowed(interaction):
            return
        await interaction.response.defer(thinking=True)
        res = await asyncio.to_thread(
            handle_variant,
            user_id=interaction.user.id,
            is_bot=bool(interaction.user.bot),
            allowed_ids=allowed_ids,
            asset_id=asset_id,
            style=style,
            artifacts_root=ARTIFACTS_ROOT,
        )
        if not res.get("ok"):
            await interaction.followup.send(f"材質變體失敗：{res.get('error')}")
            return
        msg = f"已完成 `{asset_id}` 材質變體 `{style}`：`{res.get('out_glb')}`"
        jpg = res.get("compare_jpg") or ""
        if jpg and os.path.isfile(jpg):
            await interaction.followup.send(msg, file=discord.File(jpg, filename=f"{asset_id}_{style}.jpg"))
        else:
            await interaction.followup.send(msg)

    @tree.command(name="3d-stl", description="Export watertight 3D-printable binary .stl (M-G)")
    async def cmd_export_stl(
        interaction: discord.Interaction,
        asset_id: str,
        height_mm: float = 120.0,
    ) -> None:
        if not _allowed(interaction):
            return
        await interaction.response.defer(thinking=True)
        res = await asyncio.to_thread(
            handle_export_stl,
            user_id=interaction.user.id,
            is_bot=bool(interaction.user.bot),
            allowed_ids=allowed_ids,
            asset_id=asset_id,
            height_mm=height_mm,
            artifacts_root=ARTIFACTS_ROOT,
        )
        if not res.get("ok"):
            await interaction.followup.send(f"3D 列印匯出失敗：{res.get('error')}")
            return
        stl_path = res.get("out_stl", "")
        msg = f"已完成 `{asset_id}` 3D 列印 `.stl`（高 `{height_mm}mm`，三角面 `{res.get('tri_count', 0)}`）：`{stl_path}`"
        if stl_path and os.path.isfile(stl_path):
            await interaction.followup.send(msg, file=discord.File(stl_path, filename=os.path.basename(stl_path)))
        else:
            await interaction.followup.send(msg)

    @tree.command(name="3d-diagnose", description="Run proactive 3D Asset Doctor diagnosis & repair suggestions")
    async def cmd_diagnose(interaction: discord.Interaction, asset_id: str) -> None:
        if not _allowed(interaction):
            return
        await interaction.response.defer(thinking=True)
        res = await asyncio.to_thread(
            handle_diagnose,
            user_id=interaction.user.id,
            is_bot=bool(interaction.user.bot),
            allowed_ids=allowed_ids,
            asset_id=asset_id,
            artifacts_root=ARTIFACTS_ROOT,
        )
        if not res.get("ok"):
            await interaction.followup.send(f"診斷失敗：{res.get('error')}")
            return
        await interaction.followup.send(
            f"**Asset Doctor: `{asset_id}`**\nHealthy: `{res.get('healthy')}`\nIssues: `{res.get('issues')}`\nActions: `{res.get('recommended_actions')}`",
            view=RepairActionView(asset_id),
        )

    @tree.command(name="3d-repair", description="Run one-click self-healing auto-repair & re-verify Tier-1 QC")
    async def cmd_repair(interaction: discord.Interaction, asset_id: str) -> None:
        if not _allowed(interaction):
            return
        await interaction.response.defer(thinking=True)
        res = await asyncio.to_thread(
            handle_repair,
            user_id=interaction.user.id,
            is_bot=bool(interaction.user.bot),
            allowed_ids=allowed_ids,
            asset_id=asset_id,
            artifacts_root=ARTIFACTS_ROOT,
        )
        if not res.get("ok"):
            await interaction.followup.send(f"自癒修復失敗：{res.get('error')}")
            return
        await interaction.followup.send(
            f"已完成 `{asset_id}` 自癒修復：Tier-1 `{'PASS' if res.get('tier1_passed') else 'FAIL'}`（{res.get('out_glb')}）"
        )

    @tree.command(name="3d-rig-qa", description="Inspect character skeleton hierarchy & per-clip Motion QA Scorecards")
    async def cmd_rig_qa(interaction: discord.Interaction, asset_id: str) -> None:
        if not _allowed(interaction):
            return
        await interaction.response.defer(thinking=True)
        res = await asyncio.to_thread(
            handle_rig_qa,
            user_id=interaction.user.id,
            is_bot=bool(interaction.user.bot),
            allowed_ids=allowed_ids,
            asset_id=asset_id,
            artifacts_root=ARTIFACTS_ROOT,
        )
        if not res.get("ok"):
            await interaction.followup.send(f"骨架動作品管失敗：{res.get('error')}")
            return
        lines = [
            f"- `{c['clip_name']}` ({c['duration_s']}s, {c['frames']}f): `{c['grade']}` | slide `{c['slide_m']}m` | minZ `{c['min_foot_z_m']}m`"
            for c in (res.get("clips") or [])[:10]
        ]
        await interaction.followup.send(
            f"**Rig & Motion QA: `{asset_id}`**（{res.get('bone_count', 0)} 骨, Humanoid {res.get('humanoid_coverage_pct', 0)}%）\n"
            + ("\n".join(lines) or "無動作軌")
        )

    @tree.command(name="3d-kit", description="Expand and run a stage-wise batch 3D theme kit (M-H)")
    async def cmd_gen_kit(
        interaction: discord.Interaction,
        theme: str,
        kit_name: Optional[str] = None,
        use_llm: bool = False,
        dry_run: bool = True,
    ) -> None:
        if not _allowed(interaction):
            return
        await interaction.response.defer(thinking=True)
        if dry_run:
            res = await asyncio.to_thread(
                handle_gen_kit,
                user_id=interaction.user.id,
                is_bot=bool(interaction.user.bot),
                allowed_ids=allowed_ids,
                theme=theme,
                kit_name=kit_name or "",
                use_llm=use_llm,
                dry_run=True,
                artifacts_root=ARTIFACTS_ROOT,
            )
        else:
            res = await _heavy_call("handle_gen_kit", {"theme": theme, "kit_name": kit_name or "", "use_llm": use_llm, "dry_run": False})
        if not res.get("ok"):
            await interaction.followup.send(f"主題包排程失敗：{res.get('error')}")
            return
        await interaction.followup.send(
            f"主題包 `{res['kit_name']}` 已排程（{res['item_count']} 件，dry_run=`{res['dry_run']}`，併發上限 `{res['max_concurrent_heavy_stages']}`）。"
        )

    @tree.command(name="3d-world", description="Plan or build a procedural 3D open world (M-D)")
    async def cmd_gen_world(
        interaction: discord.Interaction,
        prompt: str,
        world_id: Optional[str] = None,
        seed: int = 42,
        dry_run: bool = True,
    ) -> None:
        if not _allowed(interaction):
            return
        await interaction.response.defer(thinking=True)
        if dry_run:
            res = await asyncio.to_thread(
                handle_gen_world,
                user_id=interaction.user.id,
                is_bot=bool(interaction.user.bot),
                allowed_ids=allowed_ids,
                prompt=prompt,
                world_id=world_id or "",
                seed=seed,
                dry_run=True,
                artifacts_root=ARTIFACTS_ROOT,
            )
        else:
            res = await _heavy_call("handle_gen_world", {"prompt": prompt, "world_id": world_id or "", "seed": seed, "dry_run": False})
        if not res.get("ok"):
            await interaction.followup.send(f"大世界建置失敗：{res.get('error')}")
            return
        await interaction.followup.send(f"3D 大世界 `{res.get('world_id')}` 已處理（passed=`{res.get('passed', True)}`）。")

    def _message_untrusted(message: "discord.Message") -> list[str]:
        """What the owner's message still carries from outside (quoted other author, forward, embed, text attachment, link)."""
        ref = getattr(message, "reference", None)
        resolved = getattr(ref, "resolved", None) if ref is not None else None
        reply_other = bool(resolved is not None and getattr(getattr(resolved, "author", None), "id", None) not in (None, OWNER_USER_ID)
                           and getattr(getattr(resolved, "author", None), "id", None) != (client.user.id if client.user else None))
        forwarded = bool(getattr(message, "message_snapshots", None)) or ("forward" in str(getattr(ref, "type", "")).lower() if ref is not None else False)
        return untrusted_reasons(
            reply_to_other=reply_other, embeds=len(message.embeds or []), forwarded=forwarded,
            attachment_names=[a.filename or "" for a in (message.attachments or [])],
            has_link=("http://" in (message.content or "") or "https://" in (message.content or "")))

    @client.event
    async def on_message(message: discord.Message) -> None:
        # P2c identity lock: bots (incl. ourselves) and webhook posts are dropped silently; only the owner id passes, from event fields only.
        if message.author.bot or getattr(message, "webhook_id", None) is not None or (client.user and message.author.id == client.user.id):
            return
        if not is_authorized(message.author.id, is_bot=False, allowed_ids=allowed_ids, webhook_id=None):
            return
        is_dm = isinstance(message.channel, discord.DMChannel)
        is_mentioned = bool(client.user and client.user in message.mentions)
        if not (is_dm or is_mentioned):
            return

        saved_atts: list[str] = []
        if message.attachments:
            os.makedirs(DISCORD_UPLOAD_DIR, exist_ok=True)
            for att in message.attachments[:4]:
                ext = os.path.splitext(att.filename or "ref.png")[1].lower() or ".png"
                dst = os.path.join(DISCORD_UPLOAD_DIR, f"{uuid.uuid4().hex[:8]}{ext}")
                await att.save(dst)
                saved_atts.append(dst)

        res = await asyncio.to_thread(
            handle_chat_message,
            user_id=message.author.id,
            is_bot=bool(message.author.bot),
            allowed_ids=allowed_ids,
            content=message.content or "",
            attachments=saved_atts or None,
            artifacts_root=ARTIFACTS_ROOT,
            untrusted=_message_untrusted(message) or None,
        )
        files = [discord.File(p, filename=os.path.basename(p)) for p in (res.get("attachments") or []) if os.path.isfile(p)]
        diag_aid = (res.get("result") or {}).get("asset_id") or res.get("asset_id") or "hero_m12d_upgraded"
        view = RepairActionView(diag_aid) if res.get("intent") == "diagnose" else None
        if view is not None:
            await message.reply(res.get("reply") or "已處理。", files=files[:4], view=view)
        else:
            await message.reply(res.get("reply") or "已處理。", files=files[:4])

    for _cmd in tree.get_commands():   # UI hint only (the real check is _allowed() in each handler): admins see it, DMs don't
        _cmd.default_permissions = discord.Permissions(administrator=True)
        _cmd.guild_only = True

    _synced = {"done": False}

    @client.event
    async def on_ready() -> None:
        if _synced["done"]:   # on_ready fires again after a reconnect; the global tree is already emptied then
            return
        _synced["done"] = True
        # P2c: guild-scoped only. The main server is hard-wired (DISCORD_GUILD_ID may only confirm it); any stale global registration is cleared.
        gid = os.environ.get("DISCORD_GUILD_ID", "").strip()
        guild = discord.Object(id=int(gid) if gid.isdigit() else MAIN_GUILD_ID)
        tree.copy_global_to(guild=guild)
        await tree.sync(guild=guild)
        tree.clear_commands(guild=None)
        await tree.sync()
        print(f"3D Factory Discord Bot logged in as {client.user} (whitelist={len(allowed_ids)}, guild-scoped commands, global cleared)", flush=True)

    return client


def main() -> int:
    token = os.environ.get("DISCORD_BOT_TOKEN", "").strip()
    if not token or token == "replace_with_your_bot_token":
        print("ERROR: DISCORD_BOT_TOKEN not configured (see config/discord_bot.env.example)", file=sys.stderr)
        return 1
    client = build_discord_bot()
    client.run(token)
    return 0


if __name__ == "__main__":
    sys.exit(main())
