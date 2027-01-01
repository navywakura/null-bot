"""Minimalist white (#FFFFF1) Discord embeds and interactive views for Null security."""

from __future__ import annotations

from typing import Any, Iterable, Optional

import discord

ACCENT = 0xFFFFF1
BOT_NAME = "Null"
NO_MENTIONS = discord.AllowedMentions.none()


def sec_embed(
    title: str = "",
    description: str = "",
    *,
    footer: Optional[str] = None,
    fields: Optional[Iterable[Any]] = None,
) -> discord.Embed:
    """Create a minimalist white (#FFFFF1) security embed branded as Null."""
    embed = discord.Embed(
        title=str(title)[:256] if title else None,
        description=str(description)[:4096] if description else None,
        color=ACCENT,
    )
    if fields:
        for item in fields:
            if isinstance(item, dict):
                name = str(item.get("name", ""))[:256] or "\u200b"
                value = str(item.get("value", ""))[:1024] or "\u200b"
                inline = bool(item.get("inline", False))
            elif len(item) == 2:
                name = str(item[0])[:256] or "\u200b"
                value = str(item[1])[:1024] or "\u200b"
                inline = False
            else:
                name = str(item[0])[:256] or "\u200b"
                value = str(item[1])[:1024] or "\u200b"
                inline = bool(item[2])
            embed.add_field(name=name, value=value, inline=inline)

    footer_text = BOT_NAME if footer is None else str(footer)
    if footer_text:
        embed.set_footer(text=footer_text[:2048])
    return embed


def ok_embed(text: str, title: str = "") -> discord.Embed:
    """Minimalist white confirmation embed."""
    return sec_embed(title=title or "Confirmado", description=str(text))


def err_embed(text: str, title: str = "") -> discord.Embed:
    """Minimalist white error embed."""
    return sec_embed(title=title or "Error", description=str(text))


def warn_embed(text: str, title: str = "") -> discord.Embed:
    """Minimalist white warning embed."""
    return sec_embed(title=title or "Aviso", description=str(text))


class PaginatorView(discord.ui.View):
    """Owner-locked minimalist embed paginator (timeout=120s)."""

    def __init__(
        self,
        embeds: list[discord.Embed],
        owner_id: int,
        *,
        timeout: float = 120.0,
    ) -> None:
        super().__init__(timeout=timeout)
        if not embeds:
            raise ValueError("PaginatorView requiere al menos un embed.")
        self.embeds = list(embeds)
        self.owner_id = int(owner_id)
        self.current_page = 0
        self.message: Optional[discord.Message] = None
        self._sync_buttons()

    def _sync_buttons(self) -> None:
        total = len(self.embeds)
        self.first_page.disabled = self.current_page <= 0
        self.prev_page.disabled = self.current_page <= 0
        self.next_page.disabled = self.current_page >= total - 1
        self.last_page.disabled = self.current_page >= total - 1
        self.page_counter.label = f"{self.current_page + 1}/{total}"

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.owner_id:
            await interaction.response.send_message(
                embed=err_embed("Solo el autor del comando puede usar estos controles."),
                ephemeral=True,
                allowed_mentions=NO_MENTIONS,
            )
            return False
        return True

    async def on_timeout(self) -> None:
        for child in self.children:
            if isinstance(child, discord.ui.Button):
                child.disabled = True
        if self.message is not None:
            try:
                await self.message.edit(view=self)
            except discord.HTTPException:
                pass

    @discord.ui.button(label="<<", style=discord.ButtonStyle.secondary)
    async def first_page(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        self.current_page = 0
        self._sync_buttons()
        await interaction.response.edit_message(
            embed=self.embeds[self.current_page],
            view=self,
            allowed_mentions=NO_MENTIONS,
        )

    @discord.ui.button(label="<", style=discord.ButtonStyle.secondary)
    async def prev_page(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if self.current_page > 0:
            self.current_page -= 1
        self._sync_buttons()
        await interaction.response.edit_message(
            embed=self.embeds[self.current_page],
            view=self,
            allowed_mentions=NO_MENTIONS,
        )

    @discord.ui.button(label="1/1", style=discord.ButtonStyle.secondary, disabled=True)
    async def page_counter(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await interaction.response.defer()

    @discord.ui.button(label=">", style=discord.ButtonStyle.secondary)
    async def next_page(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if self.current_page < len(self.embeds) - 1:
            self.current_page += 1
        self._sync_buttons()
        await interaction.response.edit_message(
            embed=self.embeds[self.current_page],
            view=self,
            allowed_mentions=NO_MENTIONS,
        )

    @discord.ui.button(label=">>", style=discord.ButtonStyle.secondary)
    async def last_page(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        self.current_page = len(self.embeds) - 1
        self._sync_buttons()
        await interaction.response.edit_message(
            embed=self.embeds[self.current_page],
            view=self,
            allowed_mentions=NO_MENTIONS,
        )


class ConfirmView(discord.ui.View):
    """Owner-locked minimalist confirmation view (timeout=120s)."""

    def __init__(
        self,
        owner_id: int,
        *,
        timeout: float = 120.0,
        confirm_label: str = "Confirmar",
        cancel_label: str = "Cancelar",
    ) -> None:
        super().__init__(timeout=timeout)
        self.owner_id = int(owner_id)
        self.value: Optional[bool] = None
        self.message: Optional[discord.Message] = None
        self.confirm_button.label = confirm_label[:80]
        self.cancel_button.label = cancel_label[:80]

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.owner_id:
            await interaction.response.send_message(
                embed=err_embed("Solo el autor del comando puede confirmar esta acción."),
                ephemeral=True,
                allowed_mentions=NO_MENTIONS,
            )
            return False
        return True

    async def on_timeout(self) -> None:
        for child in self.children:
            if isinstance(child, discord.ui.Button):
                child.disabled = True
        if self.message is not None:
            try:
                await self.message.edit(view=self)
            except discord.HTTPException:
                pass

    @discord.ui.button(label="Confirmar", style=discord.ButtonStyle.primary)
    async def confirm_button(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        self.value = True
        self.stop()
        await interaction.response.edit_message(view=None, allowed_mentions=NO_MENTIONS)

    @discord.ui.button(label="Cancelar", style=discord.ButtonStyle.secondary)
    async def cancel_button(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        self.value = False
        self.stop()
        await interaction.response.edit_message(view=None, allowed_mentions=NO_MENTIONS)
