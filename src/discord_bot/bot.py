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
from src.discord_bot.handlers import (
    handle_animate,
    handle_export,
    handle_gen3d,
    handle_qc,
    handle_spellcast,
    handle_status,
    is_authorized,
    parse_allowed_user_ids,
)

ARTIFACTS_ROOT = os.path.realpath(os.environ.get("FACTORY_ARTIFACTS_ROOT", DEFAULT_ARTIFACTS_ROOT))
DISCORD_UPLOAD_DIR = os.path.join(ARTIFACTS_ROOT, "uploads", "discord")

CategoryLiteral = Literal["prop", "hero", "modular"]
ProfileLiteral = Literal["personal_unrestricted", "commercial_clean", "research"]
EngineLiteral = Literal["godot", "unity", "threejs"]
MeshEngineLiteral = Literal["trellis32", "pixal3d", "pixal3d_mv", "partcrafter", "holopart", "hunyuan21", "hunyuan2mv", "partpacker", "direct3d_s2"]
TexSizeLiteral = Literal[512, 1024, 2048]


def build_discord_bot() -> Any:
    if discord is None or app_commands is None:
        raise RuntimeError(
            "discord.py is not installed. Create a project-local venv:\n"
            "  python3 -m venv .venv-bot && .venv-bot/bin/pip install -r config/requirements-bot.txt"
        )

    allowed_ids = parse_allowed_user_ids()
    if not allowed_ids:
        raise RuntimeError("DISCORD_ALLOWED_USER_IDS must contain at least one numeric User ID")

    intents = discord.Intents.default()
    client = discord.Client(intents=intents)
    tree = app_commands.CommandTree(client)

    def _allowed(interaction: discord.Interaction) -> bool:
        return is_authorized(interaction.user.id, is_bot=bool(interaction.user.bot), allowed_ids=allowed_ids)

    @tree.command(name="gen3d", description="Generate a 3D asset via Spoke B DAG pipeline")
    @app_commands.describe(
        prompt="Text prompt describing the 3D asset",
        category="prop / hero / modular",
        profile="personal_unrestricted (default), commercial_clean, or research",
        mesh_engine="Optional explicit mesh generation engine",
        target_tris="Optional target triangle budget",
        tex_size="Texture resolution (512 / 1024 / 2048)",
        seed="Deterministic random seed",
        part_split="Enable PartCrafter multi-part generation",
        enable_rigging="Enable M12d hero auto-rigging (hero only)",
        motion_prompt="Optional motion prompt for hero animation",
        image="Optional reference image attachment",
    )
    async def cmd_gen3d(
        interaction: discord.Interaction,
        prompt: str,
        category: CategoryLiteral = "prop",
        profile: ProfileLiteral = "personal_unrestricted",
        mesh_engine: Optional[MeshEngineLiteral] = None,
        target_tris: Optional[int] = None,
        tex_size: TexSizeLiteral = 1024,
        seed: int = 42,
        part_split: bool = False,
        enable_rigging: bool = False,
        motion_prompt: Optional[str] = None,
        image: Optional[discord.Attachment] = None,
    ) -> None:
        if not _allowed(interaction):
            return

        await interaction.response.defer(thinking=True)
        refs: list[str] = []
        if image is not None:
            os.makedirs(DISCORD_UPLOAD_DIR, exist_ok=True)
            ext = os.path.splitext(image.filename or "ref.png")[1].lower() or ".png"
            dst = os.path.join(DISCORD_UPLOAD_DIR, f"{uuid.uuid4().hex[:8]}{ext}")
            await image.save(dst)
            refs.append(dst)

        res = handle_gen3d(
            user_id=interaction.user.id,
            is_bot=bool(interaction.user.bot),
            allowed_ids=allowed_ids,
            prompt=prompt,
            reference_images=refs or None,
            category=category,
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
        await interaction.followup.send(
            f"已入列 3D 任務 `{job_id}`（資產 `{asset_id}`，類型 `{category}`，模式 `{profile}`）。完成後將回傳結果與 6 視角 QC 拼圖。"
        )

        final_state = await asyncio.to_thread(run_asset_dag, job_id, ARTIFACTS_ROOT)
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

    @tree.command(name="status", description="Show recent 3D jobs and gpu-lease status")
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

    @tree.command(name="qc", description="Show Tier-1/Tier-2 QC report and 6-view sheet for an asset")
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

    @tree.command(name="export", description="Export a published 3D asset to godot / unity / threejs")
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

    @tree.command(name="animate", description="Generate and attach a motion clip to a rigged hero asset")
    async def cmd_animate(interaction: discord.Interaction, asset_id: str, motion_prompt: str) -> None:
        if not _allowed(interaction):
            return
        await interaction.response.defer(thinking=True)
        res = await asyncio.to_thread(
            handle_animate,
            user_id=interaction.user.id,
            is_bot=bool(interaction.user.bot),
            allowed_ids=allowed_ids,
            asset_id=asset_id,
            motion_prompt=motion_prompt,
            artifacts_root=ARTIFACTS_ROOT,
        )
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

    @tree.command(name="spellcast", description="List Spellcast3D exports or relay-import one into Spoke B")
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
            files = res.get("exports") or []
            lines = [f"- `{f['rel_path']}` ({f.get('size_bytes', 0)} B)" for f in files[:15]]
            await interaction.response.send_message("**Spellcast3D Exports**\n" + ("\n".join(lines) or "目錄目前無檔案"))
            return
        await interaction.response.send_message(
            f"已從 Spellcast3D 接力入列：`{res['job_id']}`（資產 `{res['asset_id']}`，類型 `{category}`）"
        )

    @client.event
    async def on_ready() -> None:
        gid = os.environ.get("DISCORD_GUILD_ID", "").strip()
        if gid.isdigit():
            guild = discord.Object(id=int(gid))
            tree.copy_global_to(guild=guild)
            await tree.sync(guild=guild)
        else:
            await tree.sync()
        print(f"3D Factory Discord Bot logged in as {client.user} (whitelist={len(allowed_ids)})", flush=True)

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
