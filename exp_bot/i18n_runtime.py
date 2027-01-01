"""Capa de localización en tiempo de ejecución para los 7 idiomas de Null.

Cubre de forma determinista y rápida (sin llamadas a LLM):
- `es` (por defecto): no-op inmediato de coste cero.
- `en`, `fr`, `zh`, `ja`, `pt`, `de`: traducción de textos de interfaz, embeds,
  botones/selects/modales, respuestas de interacciones (slash, componentes y
  modales) y descripciones nativas de comandos slash (`NullCommandTranslator`).

Los tokens de Discord (`<@id>`, `<#id>`, `<@&id>`, `<a?:emoji:id>`, `</cmd:id>`,
`<t:ts:fmt>`), URLs y bloques/fragmentos de código con comillas invertidas se
protegen antes de traducir y se restauran intactos.
"""

from __future__ import annotations

import functools
import re
from collections.abc import Sequence
from typing import Any

import discord
from discord import app_commands

SUPPORTED_LANGS: tuple[str, ...] = ("es", "en", "fr", "zh", "ja", "pt", "de")
TARGET_LANGS: tuple[str, ...] = ("en", "fr", "zh", "ja", "pt", "de")
_LANG_INDEX: dict[str, int] = {lang: idx for idx, lang in enumerate(TARGET_LANGS)}

DISCORD_LOCALE_MAP: dict[discord.Locale, str] = {
    discord.Locale.american_english: "en",
    discord.Locale.british_english: "en",
    discord.Locale.french: "fr",
    discord.Locale.chinese: "zh",
    discord.Locale.taiwan_chinese: "zh",
    discord.Locale.japanese: "ja",
    discord.Locale.brazil_portuguese: "pt",
    discord.Locale.german: "de",
}

# Límites oficiales de Discord para textos en embeds, componentes y comandos.
_LIMIT_EMBED_TITLE = 256
_LIMIT_EMBED_DESC = 4096
_LIMIT_EMBED_AUTHOR = 256
_LIMIT_EMBED_FOOTER = 2048
_LIMIT_FIELD_NAME = 256
_LIMIT_FIELD_VALUE = 1024
_LIMIT_BUTTON_LABEL = 80
_LIMIT_SELECT_PLACEHOLDER = 150
_LIMIT_SELECT_OPTION = 100
_LIMIT_MODAL_TITLE = 45
_LIMIT_TEXT_INPUT_LABEL = 45
_LIMIT_TEXT_INPUT_PLACEHOLDER = 100
_LIMIT_COMMAND_DESC = 100

# Marcadores en el Área de Uso Privado Unicode: imposibles de colisionar con UI o regex ASCII.
_TOK_OPEN = "\uE000"
_TOK_CLOSE = "\uE001"

_PROTECT_TOKEN_RE = re.compile(
    r"```[\s\S]*?```"
    r"|`[^`\n]+`"
    r"|</[^:>\n]+:\d+>"
    r"|<a?:[A-Za-z0-9_]+:\d+>"
    r"|<@!?\d+>"
    r"|<@&\d+>"
    r"|<#\d+>"
    r"|<t:\d+(?::[tTdDfFR])?>"
    r"|https?://[^\s<>)\]]+"
)
_RESTORE_TOKEN_RE = re.compile(rf"{_TOK_OPEN}(\d+){_TOK_CLOSE}")
_ONLY_TOKENS_OR_PUNCT_RE = re.compile(rf"^(?:{_TOK_OPEN}\d+{_TOK_CLOSE}|[\s\d.,:;!?·—–\-/()\[\]<>|•*#%+~])*$")
_LEADING_PREFIX_RE = re.compile(rf"^((?:(?:{_TOK_OPEN}\d+{_TOK_CLOSE}|•|-|✅|⚠️|❌|🛡️|🔒|🔓|📌)\s*)+)(.*)$")

# Detección de embeds especiales cuyo cuerpo contiene texto de usuario que NO debe re-traducirse.
_TRANSLATE_TITLE_PREFIXES: dict[str, tuple[str, ...]] = {
    "es": ("Traducción · ",),
    "en": ("Translation · ",),
    "fr": ("Traduction · ",),
    "zh": ("翻译 · ",),
    "ja": ("翻訳 · ",),
    "pt": ("Tradução · ",),
    "de": ("Übersetzung · ",),
}
_TRANSCRIBE_TITLES: dict[str, str] = {
    "es": "Transcripción",
    "en": "Transcription",
    "fr": "Transcription",
    "zh": "转录",
    "ja": "文字起こし",
    "pt": "Transcrição",
    "de": "Transkription",
}
_ORIGINAL_HEADER_RE = re.compile(r"^\*\*Original \(([^)]+)\)\*\*")

# Cada tupla sigue estrictamente el orden: (en, fr, zh, ja, pt, de).
TransTuple = tuple[str, str, str, str, str, str]

_EXACT_UI: dict[str, TransTuple] = {
    # ------------------------------------------------------------------
    # Estados, booleanos y valores comunes
    # ------------------------------------------------------------------
    "Sí": ("Yes", "Oui", "是", "はい", "Sim", "Ja"),
    "No": ("No", "Non", "否", "いいえ", "Não", "Nein"),
    "Activado": ("Enabled", "Activé", "已启用", "有効", "Ativado", "Aktiviert"),
    "Desactivado": ("Disabled", "Désactivé", "已禁用", "無効", "Desativado", "Deaktiviert"),
    "Activada": ("Enabled", "Activée", "已启用", "有効", "Ativada", "Aktiviert"),
    "Desactivada": ("Disabled", "Désactivée", "已禁用", "無効", "Desativada", "Deaktiviert"),
    "Activo": ("Active", "Actif", "活跃", "有効", "Ativo", "Aktiv"),
    "Inactivo": ("Inactive", "Inactif", "未激活", "無効", "Inativo", "Inaktiv"),
    "Habilitado": ("Enabled", "Activé", "已启用", "有効", "Habilitado", "Aktiviert"),
    "Deshabilitado": ("Disabled", "Désactivé", "已禁用", "無効", "Desabilitado", "Deaktiviert"),
    "Ninguno": ("None", "Aucun", "无", "なし", "Nenhum", "Keine"),
    "Ninguna": ("None", "Aucune", "无", "なし", "Nenhuma", "Keine"),
    "Sin motivo": ("No reason", "Aucune raison", "无原因", "理由なし", "Sem motivo", "Kein Grund"),
    "Sin contenido": ("No content", "Aucun contenu", "无内容", "内容なし", "Sem conteúdo", "Kein Inhalt"),
    "Sin tema": ("No topic", "Aucun sujet", "无主题", "トピックなし", "Sem tópico", "Kein Thema"),
    "Sin categoría": ("No category", "Aucune catégorie", "无分类", "カテゴリなし", "Sem categoria", "Keine Kategorie"),
    "Sin límite": ("No limit", "Aucune limite", "无限制", "制限なし", "Sem limite", "Kein Limit"),
    "Ausente": ("Away", "Absent", "离开", "離席中", "Ausente", "Abwesend"),
    "Global": ("Global", "Global", "全局", "グローバル", "Global", "Global"),
    "Servidor": ("Server", "Serveur", "服务器", "サーバー", "Servidor", "Server"),
    "Humano": ("Human", "Humain", "人类", "人間", "Humano", "Mensch"),
    "Bot": ("Bot", "Bot", "机器人", "ボット", "Bot", "Bot"),
    "Finalizado": ("Finished", "Terminé", "已结束", "終了", "Finalizado", "Beendet"),
    "Editar configuración": (
        "Edit settings",
        "Modifier la config",
        "编辑配置",
        "設定を編集",
        "Editar configuração",
        "Einstellungen bearbeiten",
    ),
    "Abrir configuración": (
        "Open setup",
        "Ouvrir la config",
        "打开配置",
        "設定を開く",
        "Abrir configuração",
        "Setup öffnen",
    ),
    "Imagen": ("Image", "Image", "图片", "画像", "Imagem", "Bild"),
    "Quitar imagen": (
        "Remove image",
        "Retirer l'image",
        "移除图片",
        "画像を削除",
        "Remover imagem",
        "Bild entfernen",
    ),
    "Pulsa el botón para abrir el formulario interactivo.": (
        "Click the button to open the interactive form.",
        "Clique sur le bouton pour ouvrir le formulaire interactif.",
        "点击下方按钮打开交互式配置表单。",
        "下のボタンを押して設定フォームを開いてください。",
        "Clique no botão para abrir o formulário interativo.",
        "Klicke auf den Button, um das interaktive Formular zu öffnen.",
    ),
    "Solo quien ejecutó el comando puede abrir este formulario.": (
        "Only the user who ran the command can open this form.",
        "Seul l'utilisateur ayant lancé la commande peut ouvrir ce formulaire.",
        "只有执行该命令的用户可以打开此表单。",
        "コマンドを実行したユーザーのみこのフォームを開けます。",
        "Apenas quem executou o comando pode abrir este formulário.",
        "Nur der Benutzer, der den Befehl ausgeführt hat, kann dieses Formular öffnen.",
    ),
    "Este comando solo se puede usar dentro de un servidor.": (
        "This command can only be used inside a server.",
        "Cette commande ne peut être utilisée que dans un serveur.",
        "此命令只能在服务器内使用。",
        "このコマンドはサーバー内でのみ使用できます。",
        "Este comando só pode ser usado dentro de um servidor.",
        "Dieser Befehl kann nur auf einem Server verwendet werden.",
    ),
    "No tienes permisos suficientes en este servidor para usar este comando.": (
        "You don't have enough permissions in this server to use this command.",
        "Tu n'as pas les permissions suffisantes sur ce serveur pour cette commande.",
        "你在此服务器中没有足够的权限使用此命令。",
        "このサーバーでこのコマンドを使用する権限がありません。",
        "Você não tem permissões suficientes neste servidor para usar este comando.",
        "Du hast auf diesem Server nicht genügend Rechte für diesen Befehl.",
    ),
    # ------------------------------------------------------------------
    # info_snipe.py: títulos, botones, campos y errores
    # ------------------------------------------------------------------
    "Avatar": ("Avatar", "Avatar", "头像", "アバター", "Avatar", "Avatar"),
    "Banner": ("Banner", "Bannière", "横幅", "バナー", "Banner", "Banner"),
    "Avatar global": ("Global Avatar", "Avatar global", "全局头像", "グローバルアバター", "Avatar global", "Globaler Avatar"),
    "Avatar del servidor": ("Server Avatar", "Avatar du serveur", "服务器头像", "サーバーアバター", "Avatar do servidor", "Server-Avatar"),
    "Banner global": ("Global Banner", "Bannière globale", "全局横幅", "グローバルバナー", "Banner global", "Globales Banner"),
    "Banner del servidor": ("Server Banner", "Bannière du serveur", "服务器横幅", "サーバーバナー", "Banner do servidor", "Server-Banner"),
    "Banner de perfil": ("Profile Banner", "Bannière de profil", "个人资料横幅", "プロフィールバナー", "Banner de perfil", "Profilbanner"),
    "Información de usuario": ("User Info", "Infos utilisateur", "用户信息", "ユーザー情報", "Informações do usuário", "Benutzerinfo"),
    "Información del servidor": ("Server Info", "Infos du serveur", "服务器信息", "サーバー情報", "Informações do servidor", "Serverinfo"),
    "Información de rol": ("Role Info", "Infos du rôle", "角色信息", "ロール情報", "Informações do cargo", "Rolleninfo"),
    "Información de canal": ("Channel Info", "Infos du salon", "频道信息", "チャンネル情報", "Informações do canal", "Kanalinfo"),
    "Historial de nombres": ("Username History", "Historique des noms", "名称历史", "名前履歴", "Histórico de nomes", "Namensverlauf"),
    "Historial de avatares": ("Avatar History", "Historique des avatars", "头像历史", "アバター履歴", "Histórico de avatares", "Avatarverlauf"),
    "Snipe": ("Snipe", "Snipe", "消息恢复", "スナイプ", "Snipe", "Snipe"),
    "EditSnipe": ("EditSnipe", "EditSnipe", "编辑恢复", "編集スナイプ", "EditSnipe", "EditSnipe"),
    "Volver a info": ("Back to Info", "Retour aux infos", "返回信息", "情報に戻る", "Voltar às infos", "Zurück zur Info"),
    "Anterior": ("Previous", "Précédent", "上一页", "前へ", "Anterior", "Zurück"),
    "Siguiente": ("Next", "Suivant", "下一页", "次へ", "Próximo", "Weiter"),
    "Usuario": ("User", "Utilisateur", "用户", "ユーザー", "Usuário", "Benutzer"),
    "Usuarios": ("Users", "Utilisateurs", "用户", "ユーザー", "Usuários", "Benutzer"),
    "Mensaje": ("Message", "Message", "消息", "メッセージ", "Mensagem", "Nachricht"),
    "Tipo": ("Type", "Type", "类型", "種類", "Tipo", "Typ"),
    "Marca de tiempo": ("Timestamp", "Horodatage", "时间戳", "タイムスタンプ", "Data e hora", "Zeitstempel"),
    "Antes": ("Before", "Avant", "修改前", "編集前", "Antes", "Vorher"),
    "Después": ("After", "Après", "修改后", "編集後", "Depois", "Nachher"),
    "Detalles": ("Details", "Détails", "详情", "詳細", "Detalhes", "Details"),
    "Detalle": ("Detail", "Détail", "详情", "詳細", "Detalhe", "Detail"),
    "Cuenta creada": ("Account Created", "Compte créé", "账号创建于", "アカウント作成日", "Conta criada", "Konto erstellt"),
    "Se unió": ("Joined", "A rejoint", "加入时间", "参加日", "Entrou", "Beigetreten"),
    "Se unió al servidor": ("Joined Server", "A rejoint le serveur", "加入服务器", "サーバー参加日", "Entrou no servidor", "Server beigetreten"),
    "Boost desde": ("Boosting Since", "Boost depuis", "助力始于", "ブースト開始", "Impulsionando desde", "Boost seit"),
    "Color de acento": ("Accent Color", "Couleur d'accent", "强调色", "アクセントカラー", "Cor de destaque", "Akzentfarbe"),
    "Roles": ("Roles", "Rôles", "身份组", "ロール", "Cargos", "Rollen"),
    "Rol": ("Role", "Rôle", "身份组", "ロール", "Cargo", "Rolle"),
    "Miembros": ("Members", "Membres", "成员", "メンバー", "Membros", "Mitglieder"),
    "Miembros totales": ("Total Members", "Membres totaux", "总成员数", "総メンバー数", "Total de membros", "Mitglieder gesamt"),
    "Canales": ("Channels", "Salons", "频道", "チャンネル", "Canais", "Kanäle"),
    "Canal": ("Channel", "Salon", "频道", "チャンネル", "Canal", "Kanal"),
    "Propietario": ("Owner", "Propriétaire", "所有者", "所有者", "Proprietário", "Besitzer"),
    "Boosts": ("Boosts", "Boosts", "服务器助力", "ブースト", "Impulsos", "Boosts"),
    "Roles y emojis": ("Roles & Emojis", "Rôles et émojis", "身份组与表情", "ロールと絵文字", "Cargos e emojis", "Rollen & Emojis"),
    "Color": ("Color", "Couleur", "颜色", "カラー", "Cor", "Farbe"),
    "Posición": ("Position", "Position", "位置", "位置", "Posição", "Position"),
    "Propiedades": ("Properties", "Propriétés", "属性", "プロパティ", "Propriedades", "Eigenschaften"),
    "Permisos clave": ("Key Permissions", "Permissions clés", "关键权限", "主要権限", "Permissões principais", "Wichtige Berechtigungen"),
    "Categoría": ("Category", "Catégorie", "分类", "カテゴリ", "Categoria", "Kategorie"),
    "Permisos sobrescritos": ("Permission Overwrites", "Permissions remplacées", "权限覆盖", "権限の上書き", "Permissões sobrescritas", "Berechtigungsüberschreibungen"),
    "Adjuntos": ("Attachments", "Pièces jointes", "附件", "添付ファイル", "Anexos", "Anhänge"),
    "Stickers": ("Stickers", "Autocollants", "贴纸", "スタンプ", "Figurinhas", "Sticker"),
    "Creado": ("Created", "Créé", "创建于", "作成日時", "Criado", "Erstellt"),
    "Modo lento": ("Slowmode", "Mode lent", "慢速模式", "低速モード", "Modo lento", "Slowmode"),
    "Límite de usuarios": ("User Limit", "Limite d'utilisateurs", "人数限制", "人数制限", "Limite de usuários", "Benutzerlimit"),
    "Tema": ("Topic", "Sujet", "主题", "トピック", "Tópico", "Thema"),
    "No hay cambios de nombre registrados para este usuario.": (
        "No username changes recorded for this user.",
        "Aucun changement de nom enregistré pour cet utilisateur.",
        "该用户暂无记录的名称更改。",
        "このユーザーの名前変更履歴はありません。",
        "Nenhuma alteração de nome registrada para este usuário.",
        "Keine Namensänderungen für diesen Benutzer erfasst.",
    ),
    "No hay avatares registrados para este usuario.": (
        "No avatars recorded for this user.",
        "Aucun avatar enregistré pour cet utilisateur.",
        "该用户暂无记录的头像历史。",
        "このユーザーのアバター履歴はありません。",
        "Nenhum avatar registrado para este usuário.",
        "Keine Avatare für diesen Benutzer erfasst.",
    ),
    "No hay mensajes eliminados recientes en este canal.": (
        "No recent deleted messages in this channel.",
        "Aucun message supprimé récemment dans ce salon.",
        "此频道近期没有已删除的消息。",
        "このチャンネルに最近の削除メッセージはありません。",
        "Não há mensagens excluídas recentes neste canal.",
        "Keine kürzlich gelöschten Nachrichten in diesem Kanal.",
    ),
    "No hay mensajes editados recientes en este canal.": (
        "No recent edited messages in this channel.",
        "Aucun message modifié récemment dans ce salon.",
        "此频道近期没有已编辑的消息。",
        "このチャンネルに最近の編集メッセージはありません。",
        "Não há mensagens editadas recentes neste canal.",
        "Keine kürzlich bearbeiteten Nachrichten in diesem Kanal.",
    ),
    "Solo quien ejecutó el comando puede navegar este historial.": (
        "Only the command author can navigate this history.",
        "Seul l'auteur de la commande peut parcourir cet historique.",
        "只有执行命令的用户才能浏览此历史记录。",
        "この履歴を操作できるのはコマンド実行者のみです。",
        "Apenas quem executou o comando pode navegar neste histórico.",
        "Nur der Befehlsautor kann diesen Verlauf durchblättern.",
    ),
    "Solo quien ejecutó el comando puede usar estos botones.": (
        "Only the command author can use these buttons.",
        "Seul l'auteur de la commande peut utiliser ces boutons.",
        "只有执行命令的用户才能使用这些按钮。",
        "これらのボタンを使えるのはコマンド実行者のみです。",
        "Apenas quem executou o comando pode usar estes botões.",
        "Nur der Befehlsautor kann diese Schaltflächen nutzen.",
    ),
    "Este comando solo funciona dentro de un servidor.": (
        "This command can only be used inside a server.",
        "Cette commande ne fonctionne que dans un serveur.",
        "此命令只能在服务器内使用。",
        "このコマンドはサーバー内でのみ使用できます。",
        "Este comando só funciona dentro de um servidor.",
        "Dieser Befehl funktioniert nur auf einem Server.",
    ),
    "Este comando solo funciona en servidores.": (
        "This command only works in servers.",
        "Cette commande ne fonctionne que dans les serveurs.",
        "此命令仅在服务器中可用。",
        "このコマンドはサーバー内でのみ動作します。",
        "Este comando só funciona em servidores.",
        "Dieser Befehl funktioniert nur auf Servern.",
    ),
    "No se pudo identificar el canal.": (
        "Could not identify the channel.",
        "Impossible d'identifier le salon.",
        "无法识别该频道。",
        "チャンネルを特定できませんでした。",
        "Não foi possível identificar o canal.",
        "Der Kanal konnte nicht identifiziert werden.",
    ),
    "Este usuario no tiene banner configurado.": (
        "This user does not have a banner set.",
        "Cet utilisateur n'a pas de bannière configurée.",
        "该用户未设置横幅。",
        "このユーザーにはバナーが設定されていません。",
        "Este usuário não tem banner configurado.",
        "Dieser Benutzer hat kein Banner festgelegt.",
    ),
    "Este miembro no tiene avatar de servidor.": (
        "This member does not have a server avatar.",
        "Ce membre n'a pas d'avatar de serveur.",
        "该成员没有设置服务器头像。",
        "このメンバーにはサーバーアバターがありません。",
        "Este membro não tem avatar de servidor.",
        "Dieses Mitglied hat keinen Server-Avatar.",
    ),
    "Este miembro no tiene banner de servidor.": (
        "This member does not have a server banner.",
        "Ce membre n'a pas de bannière de serveur.",
        "该成员没有设置服务器横幅。",
        "このメンバーにはサーバーバナーがありません。",
        "Este membro não tem banner de servidor.",
        "Dieses Mitglied hat kein Server-Banner.",
    ),
    "General": ("General", "Général", "常规", "基本情報", "Geral", "Allgemein"),
    "Roles y Expresiones": (
        "Roles & Expressions",
        "Rôles et expressions",
        "身份组与表情",
        "ロールと表現",
        "Cargos e Expressões",
        "Rollen & Ausdrücke",
    ),
    "Boosts y Límites": (
        "Boosts & Limits",
        "Boosts et limites",
        "助力与限制",
        "ブーストと上限",
        "Impulsos e Limites",
        "Boosts & Limits",
    ),
    "Recursos visuales": (
        "Visual Assets",
        "Ressources visuelles",
        "视觉资源",
        "ビジュアル素材",
        "Recursos visuais",
        "Visuelle Medien",
    ),
    "Funciones destacadas": (
        "Highlighted Features",
        "Fonctionnalités phares",
        "特色功能",
        "主な機能",
        "Recursos em destaque",
        "Hervorgehobene Funktionen",
    ),
    "Miembros (aprox.)": (
        "Members (approx.)",
        "Membres (env.)",
        "成员（约）",
        "メンバー（概算）",
        "Membros (aprox.)",
        "Mitglieder (ca.)",
    ),
    "Expresiones": (
        "Expressions",
        "Expressions",
        "表情与贴纸",
        "絵文字・スタンプ",
        "Expressões",
        "Ausdrücke",
    ),
    "Insignias": ("Badges", "Badges", "徽章", "バッジ", "Insígnias", "Abzeichen"),
    "Apodo": ("Nickname", "Pseudo", "昵称", "ニックネーム", "Apelido", "Spitzname"),
    "Icono": ("Icon", "Icône", "图标", "アイコン", "Ícone", "Symbol"),
    "Fondo": ("Splash", "Arrière-plan", "背景图", "背景画像", "Fundo", "Hintergrund"),
    "Fondo Discovery": (
        "Discovery Splash",
        "Fond Découverte",
        "发现页背景",
        "ディスカバリー背景",
        "Fundo Discovery",
        "Entdecken-Hintergrund",
    ),
    "Vista previa pública": (
        "Public Preview",
        "Aperçu public",
        "公开预览",
        "公開プレビュー",
        "Prévia pública",
        "Öffentliche Vorschau",
    ),
    "Perfil global": (
        "Global Profile",
        "Profil global",
        "全局资料",
        "グローバルプロフィール",
        "Perfil global",
        "Globales Profil",
    ),
    "Servidor no disponible": (
        "Server Unavailable",
        "Serveur indisponible",
        "服务器不可用",
        "サーバーを利用できません",
        "Servidor indisponível",
        "Server nicht verfügbar",
    ),
    "Desconocido": ("Unknown", "Inconnu", "未知", "不明", "Desconhecido", "Unbekannt"),
    "Baja": ("Low", "Faible", "低", "低", "Baixa", "Niedrig"),
    "Media": ("Medium", "Moyenne", "中", "中", "Média", "Mittel"),
    "Alta": ("High", "Élevée", "高", "高", "Alta", "Hoch"),
    "Máxima": ("Highest", "Maximale", "最高", "最高", "Máxima", "Höchste"),
    "Requerido": ("Required", "Requis", "必需", "必須", "Obrigatório", "Erforderlich"),
    "Miembros sin rol": (
        "Members without roles",
        "Membres sans rôle",
        "无身份组成员",
        "ロールなしのメンバー",
        "Membros sem cargo",
        "Mitglieder ohne Rolle",
    ),
    "Todos los miembros": (
        "All members",
        "Tous les membres",
        "所有成员",
        "すべてのメンバー",
        "Todos os membros",
        "Alle Mitglieder",
    ),
    "Este servidor no tiene icono.": (
        "This server does not have an icon.",
        "Ce serveur n'a pas d'icône.",
        "此服务器没有图标。",
        "このサーバーにはアイコンがありません。",
        "Este servidor não tem ícone.",
        "Dieser Server hat kein Symbol.",
    ),
    "Este servidor no tiene banner.": (
        "This server does not have a banner.",
        "Ce serveur n'a pas de bannière.",
        "此服务器没有横幅。",
        "このサーバーにはバナーがありません。",
        "Este servidor não tem banner.",
        "Dieser Server hat kein Banner.",
    ),
    "Este servidor no tiene fondo configurado.": (
        "This server does not have a splash set.",
        "Ce serveur n'a pas d'arrière-plan configuré.",
        "此服务器未设置背景图。",
        "このサーバーには背景画像が設定されていません。",
        "Este servidor não tem fundo configurado.",
        "Dieser Server hat keinen Hintergrund festgelegt.",
    ),
    "Fondo del servidor.": (
        "Server splash.",
        "Arrière-plan du serveur.",
        "服务器背景图。",
        "サーバーの背景画像。",
        "Fundo do servidor.",
        "Server-Hintergrund.",
    ),
    "ID de usuario inválido. Introduce un ID numérico de Discord o una mención válida (`<@ID>`).": (
        "Invalid user ID. Enter a numeric Discord ID or a valid mention (`<@ID>`).",
        "ID d'utilisateur invalide. Saisis un ID Discord numérique ou une mention valide (`<@ID>`).",
        "无效的用户 ID。请输入有效的数字 Discord ID 或提及 (`<@ID>`)。",
        "無効なユーザーIDです。数値のDiscord IDまたは有効なメンション (`<@ID>`) を入力してください。",
        "ID de usuário inválido. Informe um ID numérico do Discord ou uma menção válida (`<@ID>`).",
        "Ungültige Benutzer-ID. Gib eine numerische Discord-ID oder eine gültige Erwähnung (`<@ID>`) an.",
    ),
    "Fuera de un servidor necesitas indicar un `servidor_id` para consultar su información.": (
        "Outside a server you must provide a `servidor_id` to look up its info.",
        "Hors d'un serveur, tu dois indiquer un `servidor_id` pour consulter ses infos.",
        "在服务器外使用时，你必须提供 `servidor_id` 以查询其信息。",
        "サーバー外では情報を照会するために `servidor_id` の指定が必要です。",
        "Fora de um servidor você precisa informar um `servidor_id` para consultar suas informações.",
        "Außerhalb eines Servers musst du eine `servidor_id` angeben, um Infos abzurufen.",
    ),
    "ID de servidor inválido. Introduce un ID numérico de Discord.": (
        "Invalid server ID. Enter a numeric Discord ID.",
        "ID de serveur invalide. Saisis un ID Discord numérique.",
        "无效的服务器 ID。请输入数字 Discord ID。",
        "無効なサーバーIDです。数値のDiscord IDを入力してください。",
        "ID de servidor inválido. Informe um ID numérico do Discord.",
        "Ungültige Server-ID. Gib eine numerische Discord-ID an.",
    ),
    "Leyendo transcripción de YouTube…": (
        "Reading YouTube transcript…",
        "Lecture de la transcription YouTube…",
        "正在读取 YouTube 字幕…",
        "YouTube の文字起こしを読み込み中…",
        "Lendo transcrição do YouTube…",
        "Lese YouTube-Transkript…",
    ),
    "No tienes permisos suficientes para usar este comando.": (
        "You do not have enough permissions to use this command.",
        "Tu n'as pas assez de permissions pour utiliser cette commande.",
        "你没有足够的权限使用此命令。",
        "このコマンドを使用する十分な権限がありません。",
        "Você não tem permissões suficientes para usar este comando.",
        "Du hast nicht genügend Berechtigungen für diesen Befehl.",
    ),
    "No tengo permisos suficientes para ejecutar este comando.": (
        "I do not have enough permissions to run this command.",
        "Je n'ai pas assez de permissions pour exécuter cette commande.",
        "我没有足够的权限执行此命令。",
        "このコマンドを実行する十分な権限がありません。",
        "Não tenho permissões suficientes para executar este comando.",
        "Mir fehlen ausreichende Berechtigungen für diesen Befehl.",
    ),
    "No tienes permisos para usar este comando.": (
        "You do not have permission to use this command.",
        "Tu n'as pas la permission d'utiliser cette commande.",
        "你没有权限使用此命令。",
        "このコマンドを使用する権限がありません。",
        "Você não tem permissão para usar este comando.",
        "Du hast keine Berechtigung für diesen Befehl.",
    ),
    # ------------------------------------------------------------------
    # mod_audit.py: moderación, AutoMod IA y auditoría
    # ------------------------------------------------------------------
    "Moderación": ("Moderation", "Modération", "管理", "モデレーション", "Moderação", "Moderation"),
    "Usuario baneado": ("User Banned", "Utilisateur banni", "用户已封禁", "ユーザーをBANしました", "Usuário banido", "Benutzer gebannt"),
    "Miembro baneado": ("Member Banned", "Membre banni", "成员已封禁", "メンバーをBANしました", "Membro banido", "Mitglied gebannt"),
    "Usuario desbaneado": ("User Unbanned", "Utilisateur débanni", "用户已解封", "ユーザーのBANを解除しました", "Usuário desbanido", "Benutzer entbannt"),
    "Miembro desbaneado": ("Member Unbanned", "Membre débanni", "成员已解封", "メンバーのBANを解除しました", "Membro desbanido", "Mitglied entbannt"),
    "Usuario expulsado": ("User Kicked", "Utilisateur expulsé", "用户已踢出", "ユーザーをキックしました", "Usuário expulso", "Benutzer gekickt"),
    "Miembro expulsado": ("Member Kicked", "Membre expulsé", "成员已踢出", "メンバーをキックしました", "Membro expulso", "Mitglied gekickt"),
    "Usuario aislado": ("User Timed Out", "Utilisateur exclu temporairement", "用户已禁言", "ユーザーをタイムアウトしました", "Usuário silenciado", "Benutzer im Timeout"),
    "Miembro aislado": ("Member Timed Out", "Membre exclu temporairement", "成员已禁言", "メンバーをタイムアウトしました", "Membro silenciado", "Mitglied im Timeout"),
    "Aislamiento retirado": ("Timeout Removed", "Exclusion temporaire levée", "已解除禁言", "タイムアウトを解除しました", "Silenciamento removido", "Timeout aufgehoben"),
    "Advertencia": ("Warning", "Avertissement", "警告", "警告", "Advertência", "Verwarnung"),
    "Advertencia registrada": ("Warning Recorded", "Avertissement enregistré", "警告已记录", "警告を記録しました", "Advertência registrada", "Verwarnung erfasst"),
    "Advertencias limpiadas": ("Warnings Cleared", "Avertissements effacés", "警告已清空", "警告をクリアしました", "Advertências limpas", "Verwarnungen gelöscht"),
    "Limpieza completada": ("Purge Completed", "Nettoyage terminé", "批量清理完成", "一括削除が完了しました", "Limpeza concluída", "Löschung abgeschlossen"),
    "Modo lento actualizado": ("Slowmode Updated", "Mode lent mis à jour", "慢速模式已更新", "低速モードを更新しました", "Modo lento atualizado", "Slowmode aktualisiert"),
    "Canal bloqueado": ("Channel Locked", "Salon verrouillé", "频道已锁定", "チャンネルをロックしました", "Canal bloqueado", "Kanal gesperrt"),
    "Canal desbloqueado": ("Channel Unlocked", "Salon déverrouillé", "频道已解锁", "チャンネルのロックを解除しました", "Canal desbloqueado", "Kanal entsperrt"),
    "Historial de moderación": ("Moderation History", "Historique de modération", "管理记录", "モデレーション履歴", "Histórico de moderação", "Moderationsverlauf"),
    "Auditoría IA de moderación": ("AI Moderation Audit", "Audit IA de modération", "AI 管理审计", "AIモデレーション監査", "Auditoria IA de moderação", "KI-Moderationsaudit"),
    "AutoMod IA": ("AI AutoMod", "AutoMod IA", "AI 自动审核", "AI AutoMod", "AutoMod IA", "KI-AutoMod"),
    "AutoMod": ("AutoMod", "AutoMod", "自动审核", "AutoMod", "AutoMod", "AutoMod"),
    "Auditoría": ("Audit Log", "Audit", "审计日志", "監査ログ", "Auditoria", "Audit-Log"),
    "Registro de auditoría": ("Audit Log", "Journal d'audit", "审计日志", "監査ログ", "Registro de auditoria", "Audit-Protokoll"),
    "AutoMod IA · Infracción detectada": (
        "AI AutoMod · Violation Detected",
        "AutoMod IA · Infraction détectée",
        "AI 自动审核 · 检测到违规",
        "AI AutoMod · 違反を検出",
        "AutoMod IA · Infração detectada",
        "KI-AutoMod · Verstoß erkannt",
    ),
    "Mensaje eliminado": ("Message Deleted", "Message supprimé", "消息已删除", "メッセージ削除", "Mensagem excluída", "Nachricht gelöscht"),
    "Borrado masivo de mensajes": ("Bulk Message Delete", "Suppression massive de messages", "批量删除消息", "メッセージ一括削除", "Exclusão em massa de mensagens", "Massenlöschung von Nachrichten"),
    "Mensaje editado": ("Message Edited", "Message modifié", "消息已编辑", "メッセージ編集", "Mensagem editada", "Nachricht bearbeitet"),
    "Canal creado": ("Channel Created", "Salon créé", "频道已创建", "チャンネル作成", "Canal criado", "Kanal erstellt"),
    "Canal eliminado": ("Channel Deleted", "Salon supprimé", "频道已删除", "チャンネル削除", "Canal excluído", "Kanal gelöscht"),
    "Canal actualizado": ("Channel Updated", "Salon mis à jour", "频道已更新", "チャンネル更新", "Canal atualizado", "Kanal aktualisiert"),
    "Rol creado": ("Role Created", "Rôle créé", "身份组已创建", "ロール作成", "Cargo criado", "Rolle erstellt"),
    "Rol eliminado": ("Role Deleted", "Rôle supprimé", "身份组已删除", "ロール削除", "Cargo excluído", "Rolle gelöscht"),
    "Rol actualizado": ("Role Updated", "Rôle mis à jour", "身份组已更新", "ロール更新", "Cargo atualizado", "Rolle aktualisiert"),
    "Miembro unido": ("Member Joined", "Membre arrivé", "成员加入", "メンバー参加", "Membro entrou", "Mitglied beigetreten"),
    "Miembro salió del servidor": ("Member Left Server", "Membre parti du serveur", "成员离开服务器", "メンバー退出", "Membro saiu do servidor", "Mitglied hat den Server verlassen"),
    "Miembro actualizado": ("Member Updated", "Membre mis à jour", "成员资料已更新", "メンバー更新", "Membro atualizado", "Mitglied aktualisiert"),
    "Actividad de voz": ("Voice Activity", "Activité vocale", "语音频道动态", "ボイスアクティビティ", "Atividade de voz", "Sprachaktivität"),
    "Canal de auditoría": ("Audit Channel", "Salon d'audit", "审计频道", "監査チャンネル", "Canal de auditoria", "Audit-Kanal"),
    "AutoMod · Aislamiento 10m": ("AutoMod · 10m Timeout", "AutoMod · Exclusion 10m", "自动审核 · 禁言10分钟", "AutoMod · 10分タイムアウト", "AutoMod · Silenciamento 10m", "AutoMod · 10m Timeout"),
    "AutoMod · Borrado": ("AutoMod · Deleted", "AutoMod · Suppression", "自动审核 · 已删除", "AutoMod · 削除", "AutoMod · Excluído", "AutoMod · Gelöscht"),
    "AutoMod · Aviso": ("AutoMod · Alert", "AutoMod · Alerte", "自动审核 · 提醒", "AutoMod · 警告", "AutoMod · Aviso", "AutoMod · Warnung"),
    "Sin permisos": ("Missing Permissions", "Permissions insuffisantes", "权限不足", "権限がありません", "Sem permissões", "Keine Berechtigungen"),
    "Permisos insuficientes": ("Insufficient Permissions", "Permissions insuffisantes", "权限不足", "権限不足", "Permissões insuficientes", "Unzureichende Berechtigungen"),
    "Acceso denegado": ("Access Denied", "Accès refusé", "访问被拒绝", "アクセス拒否", "Acesso negado", "Zugriff verweigert"),
    "No hay casos de moderación registrados.": (
        "No moderation cases recorded.",
        "Aucun cas de modération enregistré.",
        "暂无管理记录。",
        "モデレーション履歴はありません。",
        "Não há casos de moderação registrados.",
        "Keine Moderationsfälle erfasst.",
    ),
    "No se encontraron mensajes de texto recientes con los filtros indicados.": (
        "No recent text messages matched the given filters.",
        "Aucun message texte récent ne correspond aux filtres indiqués.",
        "未找到符合所选条件的近期文本消息。",
        "指定した条件に一致する最近のメッセージはありませんでした。",
        "Nenhuma mensagem de texto recente encontrada com os filtros informados.",
        "Keine aktuellen Textnachrichten mit den angegebenen Filtern gefunden.",
    ),
    "Por favor, respeta las normas del servidor para evitar sanciones mayores.": (
        "Please follow the server rules to avoid stricter sanctions.",
        "Merci de respecter les règles du serveur afin d'éviter des sanctions plus sévères.",
        "请遵守服务器规则，以避免更严厉的处罚。",
        "より重い処罰を避けるため、サーバールールを守ってください。",
        "Por favor, respeite as regras do servidor para evitar sanções maiores.",
        "Bitte halte dich an die Serverregeln, um strengere Maßnahmen zu vermeiden.",
    ),
    "Necesitas el permiso **Banear miembros** para usar este comando.": (
        "You need the **Ban Members** permission to use this command.",
        "Tu as besoin de la permission **Bannir des membres** pour utiliser cette commande.",
        "你需要**封禁成员**权限才能使用此命令。",
        "このコマンドを使用するには**メンバーをBAN**権限が必要です。",
        "Você precisa da permissão **Banir membros** para usar este comando.",
        "Du benötigst die Berechtigung **Mitglieder bannen**, um diesen Befehl zu nutzen.",
    ),
    "No tengo permiso de **Banear miembros** en este servidor.": (
        "I lack the **Ban Members** permission in this server.",
        "Je n'ai pas la permission **Bannir des membres** sur ce serveur.",
        "我在此服务器没有**封禁成员**权限。",
        "このサーバーで**メンバーをBAN**する権限がありません。",
        "Não tenho permissão de **Banir membros** neste servidor.",
        "Mir fehlt die Berechtigung **Mitglieder bannen** auf diesem Server.",
    ),
    "Necesitas el permiso **Expulsar miembros** para usar este comando.": (
        "You need the **Kick Members** permission to use this command.",
        "Tu as besoin de la permission **Expulser des membres** pour utiliser cette commande.",
        "你需要**踢出成员**权限才能使用此命令。",
        "このコマンドを使用するには**メンバーをキック**権限が必要です。",
        "Você precisa da permissão **Expulsar membros** para usar este comando.",
        "Du benötigst die Berechtigung **Mitglieder kicken**, um diesen Befehl zu nutzen.",
    ),
    "No tengo permiso de **Expulsar miembros** en este servidor.": (
        "I lack the **Kick Members** permission in this server.",
        "Je n'ai pas la permission **Expulser des membres** sur ce serveur.",
        "我在此服务器没有**踢出成员**权限。",
        "このサーバーで**メンバーをキック**する権限がありません。",
        "Não tenho permissão de **Expulsar membros** neste servidor.",
        "Mir fehlt die Berechtigung **Mitglieder kicken** auf diesem Server.",
    ),
    "Necesitas el permiso **Aislar miembros** para usar este comando.": (
        "You need the **Timeout Members** permission to use this command.",
        "Tu as besoin de la permission **Exclure temporairement des membres** pour utiliser cette commande.",
        "你需要**禁言成员**权限才能使用此命令。",
        "このコマンドを使用するには**メンバーをタイムアウト**権限が必要です。",
        "Você precisa da permissão **Colocar membros de castigo** para usar este comando.",
        "Du benötigst die Berechtigung **Mitglieder in Timeout versetzen**.",
    ),
    "No tengo permiso de **Aislar miembros** en este servidor.": (
        "I lack the **Timeout Members** permission in this server.",
        "Je n'ai pas la permission **Exclure temporairement des membres** sur ce serveur.",
        "我在此服务器没有**禁言成员**权限。",
        "このサーバーで**メンバーをタイムアウト**する権限がありません。",
        "Não tenho permissão de **Colocar membros de castigo** neste servidor.",
        "Mir fehlt die Berechtigung **Mitglieder in Timeout versetzen** auf diesem Server.",
    ),
    "Necesitas el permiso **Banear miembros**.": (
        "You need the **Ban Members** permission.",
        "Tu as besoin de la permission **Bannir des membres**.",
        "你需要**封禁成员**权限。",
        "**メンバーをBAN**権限が必要です。",
        "Você precisa da permissão **Banir membros**.",
        "Du benötigst die Berechtigung **Mitglieder bannen**.",
    ),
    "No tengo permiso de **Banear miembros**.": (
        "I lack the **Ban Members** permission.",
        "Je n'ai pas la permission **Bannir des membres**.",
        "我没有**封禁成员**权限。",
        "**メンバーをBAN**する権限がありません。",
        "Não tenho permissão de **Banir membros**.",
        "Mir fehlt die Berechtigung **Mitglieder bannen**.",
    ),
    "Necesitas el permiso **Aislar miembros**.": (
        "You need the **Timeout Members** permission.",
        "Tu as besoin de la permission **Exclure temporairement des membres**.",
        "你需要**禁言成员**权限。",
        "**メンバーをタイムアウト**権限が必要です。",
        "Você precisa da permissão **Colocar membros de castigo**.",
        "Du benötigst die Berechtigung **Mitglieder in Timeout versetzen**.",
    ),
    "No tengo permiso de **Aislar miembros**.": (
        "I lack the **Timeout Members** permission.",
        "Je n'ai pas la permission **Exclure temporairement des membres**.",
        "我没有**禁言成员**权限。",
        "**メンバーをタイムアウト**する権限がありません。",
        "Não tenho permissão de **Colocar membros de castigo**.",
        "Mir fehlt die Berechtigung **Mitglieder in Timeout versetzen**.",
    ),
    "Necesitas permisos de **Administrador** o **Aislar miembros**.": (
        "You need **Administrator** or **Timeout Members** permission.",
        "Tu as besoin de la permission **Administrateur** ou **Exclure temporairement**.",
        "你需要**管理员**或**禁言成员**权限。",
        "**管理者**または**タイムアウト**権限が必要です。",
        "Você precisa das permissões **Administrador** ou **Silenciar membros**.",
        "Du benötigst **Administrator** oder **Timeout**-Berechtigungen.",
    ),
    "Necesitas el permiso **Gestionar mensajes**.": (
        "You need the **Manage Messages** permission.",
        "Tu as besoin de la permission **Gérer les messages**.",
        "你需要**管理消息**权限。",
        "**メッセージの管理**権限が必要です。",
        "Você precisa da permissão **Gerenciar mensagens**.",
        "Du benötigst die Berechtigung **Nachrichten verwalten**.",
    ),
    "Necesitas el permiso **Gestionar canales**.": (
        "You need the **Manage Channels** permission.",
        "Tu as besoin de la permission **Gérer les salons**.",
        "你需要**管理频道**权限。",
        "**チャンネルの管理**権限が必要です。",
        "Você precisa da permissão **Gerenciar canais**.",
        "Du benötigst die Berechtigung **Kanäle verwalten**.",
    ),
    "Necesitas permisos de **Ver canal** y **Leer historial de mensajes** en este canal para analizarlo.": (
        "You need **View Channel** and **Read Message History** permissions to analyze this channel.",
        "Tu as besoin des permissions **Voir le salon** et **Voir les anciens messages** pour analyser ce salon.",
        "你需要此频道的**查看频道**和**阅读消息历史**权限才能进行分析。",
        "このチャンネルを分析するには**チャンネルを見る**と**メッセージ履歴を読む**権限が必要です。",
        "Você precisa de **Ver canal** e **Ler histórico de mensagens** neste canal para analisá-lo.",
        "Du benötigst **Kanal ansehen** und **Nachrichtenverlauf lesen**, um diesen Kanal zu analysieren.",
    ),
    "Duración inválida. Usa formatos como `10m`, `2h`, `1d` o `1h30m` (máximo `28d`).": (
        "Invalid duration. Use formats like `10m`, `2h`, `1d`, or `1h30m` (max `28d`).",
        "Durée invalide. Utilise des formats comme `10m`, `2h`, `1d` ou `1h30m` (max `28d`).",
        "时长格式无效。请使用如 `10m`、`2h`、`1d` 或 `1h30m`（最长 `28d`）。",
        "期間が無効です。`10m`、`2h`、`1d`、`1h30m` の形式で指定してください（最大 `28d`）。",
        "Duração inválida. Use formatos como `10m`, `2h`, `1d` ou `1h30m` (máximo `28d`).",
        "Ungültige Dauer. Verwende Formate wie `10m`, `2h`, `1d` oder `1h30m` (max. `28d`).",
    ),
    "La duración máxima de aislamiento permitida por Discord es de **28 días**.": (
        "The maximum timeout duration allowed by Discord is **28 days**.",
        "La durée maximale d'exclusion autorisée par Discord est de **28 jours**.",
        "Discord 允许的最长禁言时长为 **28 天**。",
        "Discordで許可されるタイムアウトの最大期間は**28日間**です。",
        "A duração máxima de silenciamento permitida pelo Discord é de **28 dias**.",
        "Die maximale von Discord erlaubte Timeout-Dauer beträgt **28 Tage**.",
    ),
    "Discord rechazó el baneo por falta de permisos o jerarquía.": (
        "Discord rejected the ban due to missing permissions or role hierarchy.",
        "Discord a refusé le bannissement faute de permissions ou de hiérarchie.",
        "由于权限不足或身份组层级限制，Discord 拒绝了封禁。",
        "権限不足またはロール階層により、DiscordがBANを拒否しました。",
        "O Discord rejeitou o banimento por falta de permissões ou hierarquia.",
        "Discord hat den Bann wegen fehlender Rechte oder Rollenhierarchie abgelehnt.",
    ),
    "Discord rechazó la expulsión por falta de permisos o jerarquía.": (
        "Discord rejected the kick due to missing permissions or role hierarchy.",
        "Discord a refusé l'expulsion faute de permissions ou de hiérarchie.",
        "由于权限不足或身份组层级限制，Discord 拒绝了踢出。",
        "権限不足またはロール階層により、Discordがキックを拒否しました。",
        "O Discord rejeitou a expulsão por falta de permissões ou hierarquia.",
        "Discord hat den Kick wegen fehlender Rechte oder Rollenhierarchie abgelehnt.",
    ),
    "Discord rechazó el aislamiento por falta de permisos o jerarquía.": (
        "Discord rejected the timeout due to missing permissions or role hierarchy.",
        "Discord a refusé l'exclusion faute de permissions ou de hiérarchie.",
        "由于权限不足或身份组层级限制，Discord 拒绝了禁言。",
        "権限不足またはロール階層により、Discordがタイムアウトを拒否しました。",
        "O Discord rejeitou o silenciamento por falta de permissões ou hierarquia.",
        "Discord hat das Timeout wegen fehlender Rechte oder Rollenhierarchie abgelehnt.",
    ),
    "Indica un ID de usuario numérico válido.": (
        "Provide a valid numeric user ID.",
        "Indique un identifiant utilisateur numérique valide.",
        "请提供有效的数字用户 ID。",
        "有効な数値のユーザーIDを指定してください。",
        "Informe um ID de usuário numérico válido.",
        "Gib eine gültige numerische Benutzer-ID an.",
    ),
    "Debes indicar un motivo para la advertencia.": (
        "You must provide a reason for the warning.",
        "Tu dois indiquer un motif pour l'avertissement.",
        "你必须提供警告原因。",
        "警告の理由を指定してください。",
        "Você deve informar um motivo para a advertência.",
        "Du musst einen Grund für die Verwarnung angeben.",
    ),
    "Este canal no soporta borrado masivo de mensajes.": (
        "This channel does not support bulk message deletion.",
        "Ce salon ne prend pas en charge la suppression massive de messages.",
        "此频道不支持批量删除消息。",
        "このチャンネルはメッセージの一括削除に対応していません。",
        "Este canal não suporta exclusão em massa de mensagens.",
        "Dieser Kanal unterstützt keine Massenlöschung von Nachrichten.",
    ),
    "No se pudo editar el modo lento de este canal.": (
        "Could not edit slowmode for this channel.",
        "Impossible de modifier le mode lent de ce salon.",
        "无法修改此频道的慢速模式。",
        "このチャンネルの低速モードを変更できませんでした。",
        "Não foi possível editar o modo lento deste canal.",
        "Slowmode für diesen Kanal konnte nicht bearbeitet werden.",
    ),
    "No se pudo bloquear este canal.": (
        "Could not lock this channel.",
        "Impossible de verrouiller ce salon.",
        "无法锁定此频道。",
        "このチャンネルをロックできませんでした。",
        "Não foi possível bloquear este canal.",
        "Dieser Kanal konnte nicht gesperrt werden.",
    ),
    "No se pudo desbloquear este canal.": (
        "Could not unlock this channel.",
        "Impossible de déverrouiller ce salon.",
        "无法解锁此频道。",
        "このチャンネルのロックを解除できませんでした。",
        "Não foi possível desbloquear este canal.",
        "Dieser Kanal konnte nicht entsperrt werden.",
    ),
    "No se puede leer el historial de este canal.": (
        "Cannot read message history in this channel.",
        "Impossible de lire l'historique de ce salon.",
        "无法读取此频道的历史消息。",
        "このチャンネルの履歴を読み取れません。",
        "Não é possível ler o histórico deste canal.",
        "Der Verlauf dieses Kanals kann nicht gelesen werden.",
    ),
    "Solo administradores pueden configurar AutoMod IA.": (
        "Only administrators can configure AI AutoMod.",
        "Seuls les administrateurs peuvent configurer l'AutoMod IA.",
        "仅管理员可以配置 AI 自动审核。",
        "AI AutoModを設定できるのは管理者のみです。",
        "Apenas administradores podem configurar o AutoMod IA.",
        "Nur Administratoren können KI-AutoMod konfigurieren.",
    ),
    "Solo administradores pueden configurar la auditoría.": (
        "Only administrators can configure the audit log.",
        "Seuls les administrateurs peuvent configurer le journal d'audit.",
        "仅管理员可以配置审计日志。",
        "監査ログを設定できるのは管理者のみです。",
        "Apenas administradores podem configurar a auditoria.",
        "Nur Administratoren können das Audit-Log konfigurieren.",
    ),
    "No tengo permisos suficientes para desbanear a ese usuario.": (
        "I lack sufficient permissions to unban that user.",
        "Je n'ai pas assez de permissions pour débannir cet utilisateur.",
        "我没有足够权限解封该用户。",
        "そのユーザーのBANを解除する権限がありません。",
        "Não tenho permissões suficientes para desbanir esse usuário.",
        "Mir fehlen die Berechtigungen, um diesen Benutzer zu entbannen.",
    ),
    "No tengo permisos o jerarquía para retirar el aislamiento.": (
        "I lack permissions or role hierarchy to remove the timeout.",
        "Je n'ai pas les permissions ou la hiérarchie pour lever l'exclusion.",
        "我没有足够权限或层级来解除禁言。",
        "タイムアウトを解除する権限または階層がありません。",
        "Não tenho permissões ou hierarquia para remover o silenciamento.",
        "Mir fehlen Berechtigungen oder Rollenhierarchie, um das Timeout aufzuheben.",
    ),
    "No tengo permiso para borrar mensajes en este canal.": (
        "I lack permission to delete messages in this channel.",
        "Je n'ai pas la permission de supprimer des messages dans ce salon.",
        "我没有在此频道删除消息的权限。",
        "このチャンネルでメッセージを削除する権限がありません。",
        "Não tenho permissão para apagar mensagens neste canal.",
        "Mir fehlt die Berechtigung, Nachrichten in diesem Kanal zu löschen.",
    ),
    "No tengo permisos para editar ese canal.": (
        "I lack permission to edit that channel.",
        "Je n'ai pas la permission de modifier ce salon.",
        "我没有编辑该频道的权限。",
        "そのチャンネルを編集する権限がありません。",
        "Não tenho permissões para editar esse canal.",
        "Mir fehlt die Berechtigung, diesen Kanal zu bearbeiten.",
    ),
    "No tengo permisos para modificar sobrescrituras en ese canal.": (
        "I lack permission to modify permission overwrites in that channel.",
        "Je n'ai pas la permission de modifier les permissions de ce salon.",
        "我没有修改该频道权限覆盖的权限。",
        "そのチャンネルの権限上書きを変更する権限がありません。",
        "Não tenho permissões para modificar sobrescritas nesse canal.",
        "Mir fehlt die Berechtigung, Überschreibungen in diesem Kanal zu ändern.",
    ),
    "No tengo permiso para leer el historial de este canal.": (
        "I lack permission to read message history in this channel.",
        "Je n'ai pas la permission de lire l'historique de ce salon.",
        "我没有读取此频道消息历史的权限。",
        "このチャンネルのメッセージ履歴を読む権限がありません。",
        "Não tenho permissão para ler o histórico deste canal.",
        "Mir fehlt die Berechtigung, den Nachrichtenverlauf dieses Kanals zu lesen.",
    ),
    "Configuración de **AutoMod IA** guardada.": (
        "**AI AutoMod** settings saved.",
        "Configuration d'**AutoMod IA** enregistrée.",
        "**AI 自动审核**配置已保存。",
        "**AI AutoMod**の設定を保存しました。",
        "Configuração do **AutoMod IA** salva.",
        "**KI-AutoMod**-Einstellungen gespeichert.",
    ),
    # ------------------------------------------------------------------
    # community.py: bumps, tags, reminders, AFK
    # ------------------------------------------------------------------
    "Ranking de Bumps": ("Bump Leaderboard", "Classement des Bumps", "顶帖排行榜", "Bumpランキング", "Ranking de Bumps", "Bump-Rangliste"),
    "Configuración de /bump": ("/bump Configuration", "Configuration de /bump", "/bump 配置", "/bump 設定", "Configuração de /bump", "/bump-Konfiguration"),
    "Estado de /bump": ("/bump Status", "État de /bump", "/bump 状态", "/bump ステータス", "Estado de /bump", "/bump-Status"),
    "Recordatorio de bump": ("Bump Reminder", "Rappel de bump", "顶帖提醒", "Bumpリマインダー", "Lembrete de bump", "Bump-Erinnerung"),
    "¡Hora de hacer bump!": ("Time to bump!", "C'est l'heure du bump !", "该顶帖了！", "Bumpの時間です！", "Hora de fazer bump!", "Zeit für einen Bump!"),
    "Tag creado": ("Tag Created", "Tag créé", "标签已创建", "タグを作成しました", "Tag criada", "Tag erstellt"),
    "Etiqueta": ("Tag", "Tag", "标签", "タグ", "Tag", "Tag"),
    "Tags": ("Tags", "Tags", "标签", "タグ", "Tags", "Tags"),
    "Recordatorio": ("Reminder", "Rappel", "提醒", "リマインダー", "Lembrete", "Erinnerung"),
    "Recordatorio programado": ("Reminder Scheduled", "Rappel programmé", "提醒已设置", "リマインダーを設定しました", "Lembrete agendado", "Erinnerung geplant"),
    "Tus recordatorios": ("Your Reminders", "Tes rappels", "你的提醒", "あなたのリマインダー", "Seus lembretes", "Deine Erinnerungen"),
    "No tienes recordatorios activos.": (
        "You have no active reminders.",
        "Tu n'as aucun rappel actif.",
        "你当前没有活跃的提醒。",
        "有効なリマインダーはありません。",
        "Você não tem lembretes ativos.",
        "Du hast keine aktiven Erinnerungen.",
    ),
    "Estado AFK activado": ("AFK Enabled", "Statut AFK activé", "已开启 AFK 状态", "AFKを有効にしました", "Modo AFK ativado", "AFK-Status aktiviert"),
    "AFK activado": ("AFK Enabled", "AFK activé", "已开启 AFK", "AFK有効", "AFK ativado", "AFK aktiviert"),
    "La detección de bumps aún no está configurada en este servidor.": (
        "Bump detection is not configured in this server yet.",
        "La détection de bumps n'est pas encore configurée sur ce serveur.",
        "此服务器尚未配置顶帖检测。",
        "このサーバーではまだBump検出が設定されていません。",
        "A detecção de bumps ainda não está configurada neste servidor.",
        "Die Bump-Erkennung ist auf diesem Server noch nicht konfiguriert.",
    ),
    "Un administrador puede activarla con `/bump setup`.": (
        "An administrator can enable it with `/bump setup`.",
        "Un administrateur peut l'activer avec `/bump setup`.",
        "管理员可使用 `/bump setup` 开启。",
        "管理者は `/bump setup` で有効にできます。",
        "Um administrador pode ativá-la com `/bump setup`.",
        "Ein Administrator kann sie mit `/bump setup` aktivieren.",
    ),
    "Solo administradores del servidor pueden configurar `/bump`.": (
        "Only server administrators can configure `/bump`.",
        "Seuls les administrateurs du serveur peuvent configurer `/bump`.",
        "只有服务器管理员可以配置 `/bump`。",
        "`/bump` を設定できるのはサーバー管理者のみです。",
        "Apenas administradores do servidor podem configurar `/bump`.",
        "Nur Serveradministratoren können `/bump` konfigurieren.",
    ),
    "Solo administradores del servidor pueden reiniciar los bumps.": (
        "Only server administrators can reset bumps.",
        "Seuls les administrateurs du serveur peuvent réinitialiser les bumps.",
        "只有服务器管理员可以重置顶帖统计。",
        "Bump統計をリセットできるのはサーバー管理者のみです。",
        "Apenas administradores do servidor podem reiniciar os bumps.",
        "Nur Serveradministratoren können Bumps zurücksetzen.",
    ),
    "Nombre de tag inválido. Usa entre 2 y 32 caracteres (`a-z`, `0-9`, `_`, `-`).": (
        "Invalid tag name. Use 2–32 characters (`a-z`, `0-9`, `_`, `-`).",
        "Nom de tag invalide. Utilise 2 à 32 caractères (`a-z`, `0-9`, `_`, `-`).",
        "标签名称无效。请使用 2–32 个字符（`a-z`、`0-9`、`_`、`-`）。",
        "タグ名が無効です。2〜32文字（`a-z`, `0-9`, `_`, `-`）を使用してください。",
        "Nome de tag inválido. Use entre 2 e 32 caracteres (`a-z`, `0-9`, `_`, `-`).",
        "Ungültiger Tag-Name. Verwende 2–32 Zeichen (`a-z`, `0-9`, `_`, `-`).",
    ),
    "Los tags de servidor solo pueden crearse dentro de un servidor. Usa ámbito `global`.": (
        "Server tags can only be created inside a server. Use `global` scope.",
        "Les tags de serveur ne peuvent être créés que dans un serveur. Utilise la portée `global`.",
        "服务器标签只能在服务器内创建，请使用 `global` 范围。",
        "サーバータグはサーバー内でのみ作成できます。`global` を使用してください。",
        "Tags de servidor só podem ser criadas em um servidor. Use o escopo `global`.",
        "Server-Tags können nur auf einem Server erstellt werden. Nutze `global`.",
    ),
    "Nombre inválido. Debe tener 2-32 caracteres alfanuméricos, `_` o `-`.": (
        "Invalid name. Must be 2–32 alphanumeric characters, `_`, or `-`.",
        "Nom invalide. Doit contenir 2 à 32 caractères alphanumériques, `_` ou `-`.",
        "名称无效。必须为 2–32 位字母数字、`_` 或 `-`。",
        "名前が無効です。2〜32文字の英数字・`_`・`-`で指定してください。",
        "Nome inválido. Deve ter 2-32 caracteres alfanuméricos, `_` ou `-`.",
        "Ungültiger Name. Muss 2–32 alphanumerische Zeichen, `_` oder `-` enthalten.",
    ),
    "El contenido del tag no puede estar vacío.": (
        "Tag content cannot be empty.",
        "Le contenu du tag ne peut pas être vide.",
        "标签内容不能为空。",
        "タグの内容を空にすることはできません。",
        "O conteúdo da tag não pode estar vazio.",
        "Der Tag-Inhalt darf nicht leer sein.",
    ),
    "Usa ámbito `global` fuera de un servidor.": (
        "Use `global` scope outside a server.",
        "Utilise la portée `global` hors d'un serveur.",
        "在服务器外请使用 `global` 范围。",
        "サーバー外では `global` を指定してください。",
        "Use o escopo `global` fora de um servidor.",
        "Verwende außerhalb eines Servers den Bereich `global`.",
    ),
    "Usa ámbito `global` cuando estés fuera de un servidor.": (
        "Use `global` scope when outside a server.",
        "Utilise la portée `global` lorsque tu es hors d'un serveur.",
        "在服务器外请使用 `global` 范围。",
        "サーバー外では `global` を指定してください。",
        "Use o escopo `global` quando estiver fora de um servidor.",
        "Verwende außerhalb eines Servers den Bereich `global`.",
    ),
    "Nombre de tag inválido.": (
        "Invalid tag name.",
        "Nom de tag invalide.",
        "标签名称无效。",
        "タグ名が無効です。",
        "Nome de tag inválido.",
        "Ungültiger Tag-Name.",
    ),
    "Solo el autor del tag o un administrador puede editarlo.": (
        "Only the tag author or an administrator can edit it.",
        "Seul l'auteur du tag ou un administrateur peut le modifier.",
        "只有标签作者或管理员可以编辑它。",
        "タグの作成者または管理者のみが編集できます。",
        "Apenas o autor da tag ou um administrador pode editá-la.",
        "Nur der Tag-Autor oder ein Administrator kann ihn bearbeiten.",
    ),
    "Este tag fue ocultado por moderación y solo un administrador puede editarlo.": (
        "This tag was hidden by moderation and only an administrator can edit it.",
        "Ce tag a été masqué par la modération et seul un administrateur peut le modifier.",
        "此标签已被审核隐藏，只有管理员可以编辑。",
        "このタグはモデレーションにより非表示にされたため、管理者のみ編集可能です。",
        "Esta tag foi ocultada pela moderação e apenas um administrador pode editá-la.",
        "Dieser Tag wurde von der Moderation ausgeblendet und darf nur von Admins bearbeitet werden.",
    ),
    "Estás bloqueado para editar tags en este ámbito.": (
        "You are blocked from editing tags in this scope.",
        "Tu n'es pas autorisé à modifier des tags dans cette portée.",
        "你已被禁止在此范围内编辑标签。",
        "この範囲でのタグ編集が制限されています。",
        "Você está bloqueado para editar tags neste escopo.",
        "Du bist für das Bearbeiten von Tags in diesem Bereich gesperrt.",
    ),
    "Solo el autor del tag o un administrador puede borrarlo.": (
        "Only the tag author or an administrator can delete it.",
        "Seul l'auteur du tag ou un administrateur peut le supprimer.",
        "只有标签作者或管理员可以删除它。",
        "タグの作成者または管理者のみが削除できます。",
        "Apenas o autor da tag ou um administrador pode excluí-la.",
        "Nur der Tag-Autor oder ein Administrator kann ihn löschen.",
    ),
    "Estás bloqueado para borrar tags en este ámbito.": (
        "You are blocked from deleting tags in this scope.",
        "Tu n'es pas autorisé à supprimer des tags dans cette portée.",
        "你已被禁止在此范围内删除标签。",
        "この範囲でのタグ削除が制限されています。",
        "Você está bloqueado para excluir tags neste escopo.",
        "Du bist für das Löschen von Tags in diesem Bereich gesperrt.",
    ),
    "Este tag fue ocultado por moderación y solo un administrador puede borrarlo.": (
        "This tag was hidden by moderation and only an administrator can delete it.",
        "Ce tag a été masqué par la modération et seul un administrateur peut le supprimer.",
        "此标签已被审核隐藏，只有管理员可以删除。",
        "このタグはモデレーションにより非表示にされたため、管理者のみ削除可能です。",
        "Esta tag foi ocultada pela moderação e apenas um administrador pode excluí-la.",
        "Dieser Tag wurde von der Moderation ausgeblendet und darf nur von Admins gelöscht werden.",
    ),
    "Indica un `usuario` o el `nombre` de un tag existente para identificar al autor.": (
        "Provide a `usuario` or the `nombre` of an existing tag to identify the author.",
        "Indique un `usuario` ou le `nombre` d'un tag existant pour identifier l'auteur.",
        "请指定 `usuario` 或已有标签的 `nombre` 以确认作者。",
        "作成者を特定するため、`usuario` または既存タグの `nombre` を指定してください。",
        "Informe um `usuario` ou o `nombre` de uma tag existente para identificar o autor.",
        "Gib einen `usuario` oder den `nombre` eines vorhandenen Tags an, um den Autor zu ermitteln.",
    ),
    # ------------------------------------------------------------------
    # steal.py: importar emoji/sticker/imagen y massrole
    # ------------------------------------------------------------------
    "Emojis importados": ("Emojis Imported", "Émojis importés", "表情已导入", "絵文字をインポートしました", "Emojis importados", "Emojis importiert"),
    "Emoji importado": ("Emoji Imported", "Émoji importé", "表情已导入", "絵文字をインポートしました", "Emoji importado", "Emoji importiert"),
    "Sticker importado": ("Sticker Imported", "Autocollant importé", "贴纸已导入", "スタンプをインポートしました", "Figurinha importada", "Sticker importiert"),
    "Rol masivo": ("Mass Role", "Rôle de masse", "批量身份组", "一括ロール", "Cargo em massa", "Massenrolle"),
    "Roles masivos completados": ("Mass Role Complete", "Rôles de masse terminés", "批量身份组操作完成", "一括ロール操作が完了しました", "Cargos em massa concluídos", "Massenrolle abgeschlossen"),
    "Procesando roles masivos...": ("Processing mass roles...", "Traitement des rôles de masse...", "正在批量处理身份组…", "一括ロールを処理中…", "Processando cargos em massa...", "Massenrollen werden verarbeitet..."),
    "Solo en servidores": ("Servers Only", "Serveurs uniquement", "仅限服务器", "サーバー限定", "Apenas em servidores", "Nur auf Servern"),
    "Sin emojis válidos": ("No Valid Emojis", "Aucun émoji valide", "无有效表情", "有効な絵文字がありません", "Sem emojis válidos", "Keine gültigen Emojis"),
    "Límite de stickers alcanzado": ("Sticker Limit Reached", "Limite d'autocollants atteinte", "贴纸数量已达上限", "スタンプ上限に達しました", "Limite de figurinhas atingido", "Sticker-Limit erreicht"),
    "Sin stickers recientes": ("No Recent Stickers", "Aucun autocollant récent", "未找到近期贴纸", "最近のスタンプがありません", "Sem figurinhas recentes", "Keine aktuellen Sticker"),
    "Sticker Lottie no compatible": ("Unsupported Lottie Sticker", "Autocollant Lottie non pris en charge", "不支持 Lottie 贴纸", "Lottieスタンプは非対応です", "Figurinha Lottie não suportada", "Lottie-Sticker nicht unterstützt"),
    "Nombre inválido": ("Invalid Name", "Nom invalide", "名称无效", "無効な名前", "Nome inválido", "Ungültiger Name"),
    "Límite de emojis alcanzado": ("Emoji Limit Reached", "Limite d'émojis atteinte", "表情数量已达上限", "絵文字上限に達しました", "Limite de emojis atingido", "Emoji-Limit erreicht"),
    "Jerarquía de roles": ("Role Hierarchy", "Hiérarchie des rôles", "身份组层级", "ロール階層", "Hierarquia de cargos", "Rollenhierarchie"),
    "Objetivo inválido": ("Invalid Target", "Cible invalide", "目标无效", "無効な対象", "Alvo inválido", "Ungültiges Ziel"),
    "Acción inválida": ("Invalid Action", "Action invalide", "操作无效", "無効な操作", "Ação inválida", "Ungültige Aktion"),
    "No se pudo obtener el sticker": ("Could Not Fetch Sticker", "Impossible de récupérer l'autocollant", "无法获取贴纸", "スタンプを取得できませんでした", "Não foi possível obter a figurinha", "Sticker konnte nicht abgerufen werden"),
    "Error al procesar el sticker": ("Sticker Processing Error", "Erreur de traitement de l'autocollant", "处理贴纸出错", "スタンプの処理エラー", "Erro ao processar a figurinha", "Fehler bei der Sticker-Verarbeitung"),
    "Error de Discord": ("Discord Error", "Erreur Discord", "Discord 错误", "Discordエラー", "Erro do Discord", "Discord-Fehler"),
    "No se pudo convertir la imagen": ("Could Not Convert Image", "Impossible de convertir l'image", "无法转换图片", "画像を変換できませんでした", "Não foi possível converter a imagem", "Bild konnte nicht konvertiert werden"),
    "Espacios": ("Slots", "Emplacements", "空位", "枠", "Espaços", "Plätze"),
    "Ya coincidían": ("Already Matched", "Déjà conformes", "已符合", "変更不要", "Já correspondiam", "Bereits passend"),
    "Fallidos": ("Failed", "Échoués", "失败", "失敗", "Falharam", "Fehlgeschlagen"),
    "Actualizados": ("Updated", "Mis à jour", "已更新", "更新済み", "Atualizados", "Aktualisiert"),
    "Omitidos": ("Skipped", "Ignorés", "已跳过", "スキップ", "Ignorados", "Übersprungen"),
    "No se pudo verificar tu identidad en este servidor.": (
        "Could not verify your identity in this server.",
        "Impossible de vérifier ton identité sur ce serveur.",
        "无法验证你在此服务器的身份。",
        "このサーバーであなたのIDを確認できませんでした。",
        "Não foi possível verificar sua identidade neste servidor.",
        "Deine Identität auf diesem Server konnte nicht überprüft werden.",
    ),
    "Necesitas el permiso **Gestionar expresiones** (`manage_expressions`) para usar este comando.": (
        "You need the **Manage Expressions** (`manage_expressions`) permission to use this command.",
        "Tu as besoin de la permission **Gérer les expressions** (`manage_expressions`).",
        "你需要**管理表情**（`manage_expressions`）权限才能使用此命令。",
        "このコマンドには**エクスプレッションの管理**（`manage_expressions`）権限が必要です。",
        "Você precisa da permissão **Gerenciar expressões** (`manage_expressions`).",
        "Du benötigst **Ausdrücke verwalten** (`manage_expressions`) für diesen Befehl.",
    ),
    "Necesito el permiso **Gestionar expresiones** (`manage_expressions`) para crear emojis o stickers aquí.": (
        "I need the **Manage Expressions** (`manage_expressions`) permission to create emojis or stickers here.",
        "J'ai besoin de la permission **Gérer les expressions** (`manage_expressions`) ici.",
        "我需要**管理表情**（`manage_expressions`）权限才能在此创建表情或贴纸。",
        "絵文字やスタンプを作成するには**エクスプレッションの管理**（`manage_expressions`）権限が必要です。",
        "Preciso da permissão **Gerenciar expressões** (`manage_expressions`) para criar emojis ou figurinhas.",
        "Ich benötige **Ausdrücke verwalten** (`manage_expressions`), um hier Emojis oder Sticker zu erstellen.",
    ),
    "Necesitas el permiso **Gestionar roles** (`manage_roles`) para usar este comando.": (
        "You need the **Manage Roles** (`manage_roles`) permission to use this command.",
        "Tu as besoin de la permission **Gérer les rôles** (`manage_roles`) pour utiliser cette commande.",
        "你需要**管理身份组**（`manage_roles`）权限才能使用此命令。",
        "このコマンドには**ロールの管理**（`manage_roles`）権限が必要です。",
        "Você precisa da permissão **Gerenciar cargos** (`manage_roles`) para usar este comando.",
        "Du benötigst **Rollen verwalten** (`manage_roles`) für diesen Befehl.",
    ),
    "Necesito el permiso **Gestionar roles** (`manage_roles`) para asignar o retirar roles.": (
        "I need the **Manage Roles** (`manage_roles`) permission to add or remove roles.",
        "J'ai besoin de la permission **Gérer les rôles** (`manage_roles`) pour modifier les rôles.",
        "我需要**管理身份组**（`manage_roles`）权限才能分配或移除身份组。",
        "ロールを付与・剥奪するには**ロールの管理**（`manage_roles`）権限が必要です。",
        "Preciso da permissão **Gerenciar cargos** (`manage_roles`) para adicionar ou remover cargos.",
        "Ich benötige **Rollen verwalten** (`manage_roles`), um Rollen hinzuzufügen oder zu entfernen.",
    ),
    "No se pudo descargar el archivo.": (
        "Could not download the file.",
        "Impossible de télécharger le fichier.",
        "无法下载文件。",
        "ファイルをダウンロードできませんでした。",
        "Não foi possível baixar o arquivo.",
        "Die Datei konnte nicht heruntergeladen werden.",
    ),
    "No se pudo descargar el archivo desde ese enlace.": (
        "Could not download the file from that link.",
        "Impossible de télécharger le fichier depuis ce lien.",
        "无法从该链接下载文件。",
        "そのリンクからファイルをダウンロードできませんでした。",
        "Não foi possível baixar o arquivo a partir desse link.",
        "Die Datei konnte von diesem Link nicht heruntergeladen werden.",
    ),
    "No se pudo comprimir la imagen por debajo de 256 KiB.": (
        "Could not compress the image below 256 KiB.",
        "Impossible de compresser l'image sous 256 Kio.",
        "无法将图片压缩至 256 KiB 以下。",
        "画像を256 KiB未満に圧縮できませんでした。",
        "Não foi possível comprimir a imagem abaixo de 256 KiB.",
        "Das Bild konnte nicht unter 256 KiB komprimiert werden.",
    ),
    "No se pudo comprimir la animación por debajo de 256 KiB.": (
        "Could not compress the animation below 256 KiB.",
        "Impossible de compresser l'animation sous 256 Kio.",
        "无法将动图压缩至 256 KiB 以下。",
        "アニメーションを256 KiB未満に圧縮できませんでした。",
        "Não foi possível comprimir a animação abaixo de 256 KiB.",
        "Die Animation konnte nicht unter 256 KiB komprimiert werden.",
    ),
    "No se pudo comprimir el sticker por debajo de 512 KiB.": (
        "Could not compress the sticker below 512 KiB.",
        "Impossible de compresser l'autocollant sous 512 Kio.",
        "无法将贴纸压缩至 512 KiB 以下。",
        "スタンプを512 KiB未満に圧縮できませんでした。",
        "Não foi possível comprimir a figurinha abaixo de 512 KiB.",
        "Der Sticker konnte nicht unter 512 KiB komprimiert werden.",
    ),
    "No se pudo leer el archivo adjunto.": (
        "Could not read the attached file.",
        "Impossible de lire le fichier joint.",
        "无法读取附件。",
        "添付ファイルを読み込めませんでした。",
        "Não foi possível ler o arquivo anexado.",
        "Die angehängte Datei konnte nicht gelesen werden.",
    ),
    "No se pudo descargar el archivo del sticker.": (
        "Could not download the sticker file.",
        "Impossible de télécharger le fichier de l'autocollant.",
        "无法下载贴纸文件。",
        "スタンプファイルをダウンロードできませんでした。",
        "Não foi possível baixar o arquivo da figurinha.",
        "Die Sticker-Datei konnte nicht heruntergeladen werden.",
    ),
    "Proporciona una URL válida.": (
        "Provide a valid URL.",
        "Fournis une URL valide.",
        "请提供有效的 URL。",
        "有効なURLを指定してください。",
        "Forneça uma URL válida.",
        "Gib eine gültige URL an.",
    ),
    "Dimensiones de imagen inválidas.": (
        "Invalid image dimensions.",
        "Dimensions d'image invalides.",
        "图片尺寸无效。",
        "画像の寸法が無効です。",
        "Dimensões de imagem inválidas.",
        "Ungültige Bildabmessungen.",
    ),
    "La imagen tiene dimensiones no soportadas.": (
        "The image has unsupported dimensions.",
        "L'image a des dimensions non prises en charge.",
        "不支持该图片尺寸。",
        "画像の寸法が非対応です。",
        "A imagem possui dimensões não suportadas.",
        "Das Bild hat nicht unterstützte Abmessungen.",
    ),
    "El sticker tiene dimensiones no soportadas.": (
        "The sticker has unsupported dimensions.",
        "L'autocollant a des dimensions non prises en charge.",
        "不支持该贴纸尺寸。",
        "スタンプの寸法が非対応です。",
        "A figurinha possui dimensões não suportadas.",
        "Der Sticker hat nicht unterstützte Abmessungen.",
    ),
    "No puedo revisar el historial de este canal.": (
        "I cannot check this channel's history.",
        "Je ne peux pas consulter l'historique de ce salon.",
        "我无法查看此频道的历史记录。",
        "このチャンネルの履歴を確認できません。",
        "Não consigo verificar o histórico deste canal.",
        "Ich kann den Verlauf dieses Kanals nicht prüfen.",
    ),
    "No puedo leer mensajes en este canal.": (
        "I cannot read messages in this channel.",
        "Je ne peux pas lire les messages dans ce salon.",
        "我无法读取此频道的消息。",
        "このチャンネルのメッセージを読めません。",
        "Não consigo ler mensagens neste canal.",
        "Ich kann keine Nachrichten in diesem Kanal lesen.",
    ),
    "No se pudo leer la imagen o animación.": (
        "Could not read the image or animation.",
        "Impossible de lire l'image ou l'animation.",
        "无法读取该图片或动图。",
        "画像またはアニメーションを読み込めませんでした。",
        "Não foi possível ler a imagem ou animação.",
        "Bild oder Animation konnte nicht gelesen werden.",
    ),
    "No se pudo leer la imagen del sticker.": (
        "Could not read the sticker image.",
        "Impossible de lire l'image de l'autocollant.",
        "无法读取贴纸图像。",
        "スタンプ画像を読み込めませんでした。",
        "Não foi possível ler a imagem da figurinha.",
        "Sticker-Bild konnte nicht gelesen werden.",
    ),
    "ID de mensaje inválido. Indica el ID numérico del mensaje o déjalo vacío.": (
        "Invalid message ID. Provide a numeric message ID or leave it empty.",
        "ID de message invalide. Indique un ID numérique ou laisse vide.",
        "消息 ID 无效。请提供数字消息 ID 或留空。",
        "メッセージIDが無効です。数値のIDを指定するか空にしてください。",
        "ID de mensagem inválido. Informe o ID numérico ou deixe vazio.",
        "Ungültige Nachrichten-ID. Gib eine numerische ID an oder lass das Feld leer.",
    ),
    "Ese mensaje no contiene ningún sticker.": (
        "That message does not contain any sticker.",
        "Ce message ne contient aucun autocollant.",
        "该消息不包含任何贴纸。",
        "そのメッセージにはスタンプが含まれていません。",
        "Essa mensagem não contém nenhuma figurinha.",
        "Diese Nachricht enthält keinen Sticker.",
    ),
    "No se pudo revisar el historial de mensajes.": (
        "Could not check message history.",
        "Impossible de consulter l'historique des messages.",
        "无法检查消息历史。",
        "メッセージ履歴を確認できませんでした。",
        "Não foi possível verificar o histórico de mensagens.",
        "Der Nachrichtenverlauf konnte nicht geprüft werden.",
    ),
    "No se encontró ningún mensaje con ese ID en este canal.": (
        "No message with that ID was found in this channel.",
        "Aucun message avec cet ID trouvé dans ce salon.",
        "在此频道中未找到该 ID 的消息。",
        "このチャンネルにそのIDのメッセージは見つかりませんでした。",
        "Nenhuma mensagem com esse ID foi encontrada neste canal.",
        "Keine Nachricht mit dieser ID in diesem Kanal gefunden.",
    ),
    "No se pudo obtener el mensaje indicado.": (
        "Could not fetch the specified message.",
        "Impossible de récupérer le message indiqué.",
        "无法获取指定的消息。",
        "指定されたメッセージを取得できませんでした。",
        "Não foi possível obter a mensagem informada.",
        "Die angegebene Nachricht konnte nicht abgerufen werden.",
    ),
    "La imagen adjunta supera el límite máximo permitido.": (
        "The attached image exceeds the maximum allowed size.",
        "L'image jointe dépasse la taille maximale autorisée.",
        "附件图片超出允许的最大大小。",
        "添付画像が最大許容サイズを超えています。",
        "A imagem anexada excede o limite máximo permitido.",
        "Das angehängte Bild überschreitet die maximal zulässige Größe.",
    ),
    "El enlace no apunta a una imagen o GIF válido.": (
        "The link does not point to a valid image or GIF.",
        "Le lien ne pointe pas vers une image ou un GIF valide.",
        "该链接未指向有效的图片或 GIF。",
        "リンク先が有効な画像またはGIFではありません。",
        "O link não aponta para uma imagem ou GIF válido.",
        "Der Link verweist auf kein gültiges Bild oder GIF.",
    ),
    "El archivo descargado está vacío.": (
        "The downloaded file is empty.",
        "Le fichier téléchargé est vide.",
        "下载的文件为空。",
        "ダウンロードされたファイルが空です。",
        "O arquivo baixado está vazio.",
        "Die heruntergeladene Datei ist leer.",
    ),
    "URL bloqueada por seguridad: destino privado o interno.": (
        "URL blocked for security: private or internal target.",
        "URL bloquée par sécurité : destination privée ou interne.",
        "出于安全原因拦截了该 URL：私有或内部地址。",
        "セキュリティによりURLをブロックしました：プライベートまたは内部アドレスです。",
        "URL bloqueada por segurança: destino privado ou interno.",
        "URL aus Sicherheitsgründen blockiert: privates oder internes Ziel.",
    ),
    "Ese sticker está en formato **Lottie (JSON vectorial)**. Discord no permite subir stickers Lottie como imagen PNG desde bots en servidores normales.": (
        "That sticker is in **Lottie (vector JSON)** format. Discord does not allow bots to upload Lottie stickers as PNG on standard servers.",
        "Cet autocollant est au format **Lottie (JSON vectoriel)**. Discord n'autorise pas les bots à importer des autocollants Lottie en PNG.",
        "该贴纸为 **Lottie（矢量 JSON）** 格式。Discord 不允许机器人在普通服务器上将其作为 PNG 上传。",
        "このスタンプは**Lottie（ベクターJSON）**形式です。通常サーバーではBotがPNGとしてアップロードできません。",
        "Essa figurinha está no formato **Lottie (JSON vetorial)**. O Discord não permite que bots enviem figurinhas Lottie como PNG.",
        "Dieser Sticker liegt im **Lottie (Vektor-JSON)**-Format vor. Discord erlaubt Bots keinen PNG-Upload von Lottie-Stickern.",
    ),
    "El nombre del emoji debe contener al menos 2 caracteres válidos (`a-z`, `0-9`, `_`).": (
        "The emoji name must contain at least 2 valid characters (`a-z`, `0-9`, `_`).",
        "Le nom de l'émoji doit contenir au moins 2 caractères valides (`a-z`, `0-9`, `_`).",
        "表情名称必须包含至少 2 个有效字符（`a-z`、`0-9`、`_`）。",
        "絵文字名は2文字以上の有効な文字（`a-z`, `0-9`, `_`）を含める必要があります。",
        "O nome do emoji deve conter pelo menos 2 caracteres válidos (`a-z`, `0-9`, `_`).",
        "Der Emoji-Name muss mindestens 2 gültige Zeichen (`a-z`, `0-9`, `_`) enthalten.",
    ),
    "No se encontró ninguna imagen. Adjunta un archivo, pasa una URL pública o asegúrate de que haya una imagen reciente en el canal.": (
        "No image found. Attach a file, provide a public URL, or make sure there is a recent image in this channel.",
        "Aucune image trouvée. Joins un fichier, fournis une URL publique ou vérifie qu'une image récente existe dans le salon.",
        "未找到图片。请附加文件、提供公开 URL 或确保频道中近期有图片。",
        "画像が見つかりませんでした。ファイルを添付するか公開URLを指定するか、チャンネル内の最新画像を確認してください。",
        "Nenhuma imagem encontrada. Anexe um arquivo, informe uma URL pública ou verifique se há uma imagem recente no canal.",
        "Kein Bild gefunden. Hänge eine Datei an, gib eine öffentliche URL an oder prüfe, ob es ein aktuelles Bild im Kanal gibt.",
    ),
    "Usa `humanos`, `bots` o `todos`.": (
        "Use `humanos`, `bots`, or `todos`.",
        "Utilise `humanos`, `bots` ou `todos`.",
        "请使用 `humanos`、`bots` 或 `todos`。",
        "`humanos`、`bots`、または `todos` を指定してください。",
        "Use `humanos`, `bots` ou `todos`.",
        "Verwende `humanos`, `bots` oder `todos`.",
    ),
    "Usa `dar` o `quitar`.": (
        "Use `dar` or `quitar`.",
        "Utilise `dar` ou `quitar`.",
        "请使用 `dar` 或 `quitar`。",
        "`dar` または `quitar` を指定してください。",
        "Use `dar` ou `quitar`.",
        "Verwende `dar` oder `quitar`.",
    ),
    "Demasiadas redirecciones al descargar el archivo.": (
        "Too many redirects while downloading the file.",
        "Trop de redirections lors du téléchargement du fichier.",
        "下载文件时重定向次数过多。",
        "ファイルのダウンロード中にリダイレクトが多すぎました。",
        "Muitos redirecionamentos ao baixar o arquivo.",
        "Zu viele Weiterleitungen beim Herunterladen der Datei.",
    ),
    "No tengo permiso para crear stickers en este servidor.": (
        "I lack permission to create stickers in this server.",
        "Je n'ai pas la permission de créer des autocollants sur ce serveur.",
        "我没有在此服务器创建贴纸的权限。",
        "このサーバーでスタンプを作成する権限がありません。",
        "Não tenho permissão para criar figurinhas neste servidor.",
        "Mir fehlt die Berechtigung, Sticker auf diesem Server zu erstellen.",
    ),
    "No tengo permiso para crear emojis en este servidor.": (
        "I lack permission to create emojis in this server.",
        "Je n'ai pas la permission de créer des émojis sur ce serveur.",
        "我没有在此服务器创建表情的权限。",
        "このサーバーで絵文字を作成する権限がありません。",
        "Não tenho permissão para criar emojis neste servidor.",
        "Mir fehlt die Berechtigung, Emojis auf diesem Server zu erstellen.",
    ),
    # ------------------------------------------------------------------
    # media_fx.py y ai_tools.py
    # ------------------------------------------------------------------
    "Media FX": ("Media FX", "Media FX", "媒体特效", "メディアFX", "Media FX", "Media FX"),
    "Descarga lista": ("Download Ready", "Téléchargement prêt", "下载完成", "ダウンロード完了", "Download pronto", "Download bereit"),
    "Caption": ("Caption", "Légende", "标题条", "キャプション", "Legenda", "Bildunterschrift"),
    "Conversión": ("Conversion", "Conversion", "格式转换", "変換", "Conversão", "Konvertierung"),
    "Redimensionado": ("Resized", "Redimensionné", "已调整尺寸", "リサイズ完了", "Redimensionado", "Größe geändert"),
    "Ampliación": ("Enlarged", "Agrandissement", "已放大", "拡大完了", "Ampliação", "Vergrößert"),
    "Compresión": ("Compression", "Compression", "压缩完成", "圧縮完了", "Compressão", "Komprimierung"),
    "Implosión": ("Implosion", "Implosion", "向心收缩", "インプロージョン", "Implosão", "Implosion"),
    "Explosión": ("Explosion", "Explosion", "向外膨胀", "エクスプロージョン", "Explosão", "Explosion"),
    "Velocidad": ("Speed", "Vitesse", "变速", "速度変更", "Velocidade", "Geschwindigkeit"),
    "Texto aplicado.": ("Text applied.", "Texte appliqué.", "文字已应用。", "テキストを適用しました。", "Texto aplicado.", "Text angewendet."),
    "Reproducción invertida.": ("Playback reversed.", "Lecture inversée.", "播放已倒放。", "逆再生にしました。", "Reprodução invertida.", "Wiedergabe umgekehrt."),
    "Velocidad y tono `1.25x`.": (
        "Speed and pitch `1.25x`.",
        "Vitesse et hauteur `1.25x`.",
        "速度与音调 `1.25x`。",
        "速度とピッチ `1.25x`。",
        "Velocidade e tom `1.25x`.",
        "Geschwindigkeit und Tonhöhe `1.25x`.",
    ),
    "Velocidad `0.82x` con eco suave.": (
        "Speed `0.82x` with soft reverb.",
        "Vitesse `0.82x` avec réverbération douce.",
        "`0.82x` 慢速并添加柔和混响。",
        "速度 `0.82x` + ソフトリバーブ。",
        "Velocidade `0.82x` com eco suave.",
        "Geschwindigkeit `0.82x` mit sanftem Hall.",
    ),
    "Texto a voz (TTS)": ("Text-to-Speech (TTS)", "Synthèse vocale (TTS)", "文字转语音 (TTS)", "テキスト読み上げ (TTS)", "Texto para voz (TTS)", "Text-zu-Sprache (TTS)"),
    "Transcripción": ("Transcription", "Transcription", "音频转录", "文字起こし", "Transcrição", "Transkription"),
    "Traducción": ("Translation", "Traduction", "翻译", "翻訳", "Tradução", "Übersetzung"),
    "Imagen editada": ("Edited Image", "Image modifiée", "图片已编辑", "画像を編集しました", "Imagem editada", "Bild bearbeitet"),
    "No se pudo iniciar el proceso multimedia.": (
        "Could not start the media process.",
        "Impossible de démarrer le traitement multimédia.",
        "无法启动媒体处理进程。",
        "メディア処理を開始できませんでした。",
        "Não foi possível iniciar o processo de mídia.",
        "Der Medienprozess konnte nicht gestartet werden.",
    ),
    "El procesamiento tardó demasiado y se canceló.": (
        "Processing took too long and was canceled.",
        "Le traitement a pris trop de temps et a été annulé.",
        "处理超时，已取消。",
        "処理がタイムアウトしてキャンセルされました。",
        "O processamento demorou muito e foi cancelado.",
        "Die Verarbeitung dauerte zu lange und wurde abgebrochen.",
    ),
    "Este archivo no contiene una pista de video válida.": (
        "This file does not contain a valid video track.",
        "Ce fichier ne contient pas de piste vidéo valide.",
        "此文件不包含有效的视频轨道。",
        "このファイルには有効な映像トラックがありません。",
        "Este arquivo não contém uma faixa de vídeo válida.",
        "Diese Datei enthält keine gültige Videospur.",
    ),
    "Este video no contiene pista de audio para aplicar el efecto.": (
        "This video has no audio track to apply the effect.",
        "Cette vidéo n'a pas de piste audio pour appliquer l'effet.",
        "此视频没有音频轨道，无法应用效果。",
        "この動画にはエフェクトを適用する音声トラックがありません。",
        "Este vídeo não contém faixa de áudio para aplicar o efeito.",
        "Dieses Video hat keine Audiospur für diesen Effekt.",
    ),
    "El archivo adjunto está vacío.": (
        "The attached file is empty.",
        "Le fichier joint est vide.",
        "附件为空。",
        "添付ファイルが空です。",
        "O arquivo anexado está vazio.",
        "Die angehängte Datei ist leer.",
    ),
    "El enlace solo contiene audio (sin pista de video). Prueba con `formato: audio`.": (
        "This link only contains audio (no video track). Try `formato: audio`.",
        "Ce lien ne contient que de l'audio (sans piste vidéo). Essaie `formato: audio`.",
        "该链接仅包含音频（无视频轨道）。请尝试 `formato: audio`。",
        "このリンクは音声のみです（映像なし）。`formato: audio` を試してください。",
        "O link contém apenas áudio (sem faixa de vídeo). Tente `formato: audio`.",
        "Dieser Link enthält nur Audio (keine Videospur). Versuche `formato: audio`.",
    ),
    "Este video no tiene pista de audio.": (
        "This video has no audio track.",
        "Cette vidéo n'a pas de piste audio.",
        "此视频没有音频轨道。",
        "この動画には音声トラックがありません。",
        "Este vídeo não tem faixa de áudio.",
        "Dieses Video hat keine Audiospur.",
    ),
    "Este archivo solo contiene audio (no tiene pista de video).": (
        "This file only contains audio (no video track).",
        "Ce fichier ne contient que de l'audio (pas de piste vidéo).",
        "此文件仅包含音频（无视频轨道）。",
        "このファイルは音声のみです（映像トラックがありません）。",
        "Este arquivo contém apenas áudio (sem faixa de vídeo).",
        "Diese Datei enthält nur Audio (keine Videospur).",
    ),
    "Discord rechazó el envío del archivo resultante. Inténtalo de nuevo.": (
        "Discord rejected uploading the output file. Please try again.",
        "Discord a refusé l'envoi du fichier résultant. Réessaie.",
        "Discord 拒绝上传结果文件，请重试。",
        "結果ファイルの送信がDiscordに拒否されました。もう一度お試しください。",
        "O Discord rejeitou o envio do arquivo resultante. Tente novamente.",
        "Discord hat das Hochladen der Ausgabedatei abgelehnt. Bitte erneut versuchen.",
    ),
    "No se pudo procesar el archivo multimedia. Comprueba que no esté dañado e inténtalo de nuevo.": (
        "Could not process the media file. Make sure it isn't corrupted and try again.",
        "Impossible de traiter le fichier multimédia. Vérifie qu'il n'est pas corrompu et réessaie.",
        "无法处理该媒体文件。请检查文件是否损坏并重试。",
        "メディアファイルを処理できませんでした。破損していないか確認して再試行してください。",
        "Não foi possível processar o arquivo de mídia. Verifique se não está corrompido e tente novamente.",
        "Die Mediendatei konnte nicht verarbeitet werden. Prüfe, ob sie beschädigt ist, und versuche es erneut.",
    ),
    "El archivo resultante supera el límite de tamaño permitido en este servidor o DM.": (
        "The output file exceeds the size limit allowed in this server or DM.",
        "Le fichier résultant dépasse la taille limite autorisée sur ce serveur ou en MP.",
        "生成的文件超出了此服务器或私信允许的大小上限。",
        "出力ファイルがこのサーバーまたはDMのサイズ上限を超えています。",
        "O arquivo resultante excede o limite de tamanho permitido neste servidor ou DM.",
        "Die Ausgabedatei überschreitet das Größenlimit für diesen Server oder diese DM.",
    ),
    "No se pudo descargar el archivo con `yt-dlp`. Comprueba que el enlace sea público y válido.": (
        "Could not download the file with `yt-dlp`. Check that the link is public and valid.",
        "Impossible de télécharger le fichier avec `yt-dlp`. Vérifie que le lien est public et valide.",
        "无法使用 `yt-dlp` 下载文件。请确认链接公开且有效。",
        "`yt-dlp` でダウンロードできませんでした。リンクが公開かつ有効か確認してください。",
        "Não foi possível baixar o arquivo com `yt-dlp`. Verifique se o link é público e válido.",
        "Datei konnte nicht mit `yt-dlp` heruntergeladen werden. Prüfe, ob der Link öffentlich und gültig ist.",
    ),
    "No se pudo procesar el archivo.": (
        "Could not process the file.",
        "Impossible de traiter le fichier.",
        "无法处理该文件。",
        "ファイルを処理できませんでした。",
        "Não foi possível processar o arquivo.",
        "Die Datei konnte nicht verarbeitet werden.",
    ),
    "El archivo adjunto no es una imagen válida.": (
        "The attached file is not a valid image.",
        "Le fichier joint n'est pas une image valide.",
        "附件不是有效的图片。",
        "添付ファイルは有効な画像ではありません。",
        "O arquivo anexado não é uma imagem válida.",
        "Die angehängte Datei ist kein gültiges Bild.",
    ),
    "El archivo adjunto no contiene una imagen válida.": (
        "The attached file does not contain a valid image.",
        "Le fichier joint ne contient pas d'image valide.",
        "附件中不包含有效的图片。",
        "添付ファイルに有効な画像が含まれていません。",
        "O arquivo anexado não contém uma imagem válida.",
        "Die angehängte Datei enthält kein gültiges Bild.",
    ),
    "La imagen pesa demasiado (máximo 10 MB).": (
        "The image is too large (max 10 MB).",
        "L'image est trop lourde (maximum 10 Mo).",
        "图片过大（最大 10 MB）。",
        "画像サイズが大きすぎます（最大10 MB）。",
        "A imagem é muito grande (máximo 10 MB).",
        "Das Bild ist zu groß (max. 10 MB).",
    ),
    "La imagen adjunta está vacía.": (
        "The attached image is empty.",
        "L'image jointe est vide.",
        "附件图片为空。",
        "添付画像が空です。",
        "A imagem anexada está vazia.",
        "Das angehängte Bild ist leer.",
    ),
    "No se pudo leer la imagen adjunta.": (
        "Could not read the attached image.",
        "Impossible de lire l'image jointe.",
        "无法读取附件图片。",
        "添付画像を読み込めませんでした。",
        "Não foi possível ler a imagem anexada.",
        "Das angehängte Bild konnte nicht gelesen werden.",
    ),
    "No se pudo descargar la imagen adjunta.": (
        "Could not download the attached image.",
        "Impossible de télécharger l'image jointe.",
        "无法下载附件图片。",
        "添付画像をダウンロードできませんでした。",
        "Não foi possível baixar a imagem anexada.",
        "Das angehängte Bild konnte nicht heruntergeladen werden.",
    ),
    "El texto para convertir a voz está vacío.": (
        "The text to convert to speech is empty.",
        "Le texte à convertir en voix est vide.",
        "要转换为语音的文本为空。",
        "読み上げるテキストが空です。",
        "O texto para converter em voz está vazio.",
        "Der Text für die Sprachausgabe ist leer.",
    ),
    "El servicio TTS no devolvió audio para ese texto.": (
        "The TTS service returned no audio for that text.",
        "Le service TTS n'a renvoyé aucun audio pour ce texte.",
        "TTS 服务未返回该文本的音频。",
        "TTSサービスがそのテキストの音声を返しませんでした。",
        "O serviço TTS não retornou áudio para esse texto.",
        "Der TTS-Dienst hat kein Audio für diesen Text zurückgegeben.",
    ),
    "El audio descargado supera el límite de 24 MB.": (
        "The downloaded audio exceeds the 24 MB limit.",
        "L'audio téléchargé dépasse la limite de 24 Mo.",
        "下载的音频超出了 24 MB 限制。",
        "ダウンロードした音声が24 MBの上限を超えています。",
        "O áudio baixado excede o limite de 24 MB.",
        "Das heruntergeladene Audio überschreitet das 24-MB-Limit.",
    ),
    "No se pudo extraer o convertir el audio con ffmpeg.": (
        "Could not extract or convert audio with ffmpeg.",
        "Impossible d'extraire ou convertir l'audio avec ffmpeg.",
        "无法使用 ffmpeg 提取或转换音频。",
        "ffmpegで音声を抽出または変換できませんでした。",
        "Não foi possível extrair ou converter o áudio com ffmpeg.",
        "Audio konnte nicht mit ffmpeg extrahiert oder konvertiert werden.",
    ),
    "El audio es demasiado grande y no se pudo dividir en segmentos.": (
        "The audio is too large and could not be split into segments.",
        "L'audio est trop volumineux et n'a pas pu être découpé en segments.",
        "音频过大，无法分段处理。",
        "音声が大きすぎて分割できませんでした。",
        "O áudio é muito grande e não pôde ser dividido em segmentos.",
        "Das Audio ist zu groß und konnte nicht in Segmente geteilt werden.",
    ),
    "No se detectó voz entendible en el audio.": (
        "No intelligible speech was detected in the audio.",
        "Aucune voix compréhensible n'a été détectée dans l'audio.",
        "音频中未检测到可识别的语音。",
        "音声から聞き取れる発話が検出されませんでした。",
        "Nenhuma fala compreensível foi detectada no áudio.",
        "Im Audio wurde keine verständliche Sprache erkannt.",
    ),
    "El texto a traducir está vacío.": (
        "The text to translate is empty.",
        "Le texte à traduire est vide.",
        "要翻译的文本为空。",
        "翻訳するテキストが空です。",
        "O texto para traduzir está vazio.",
        "Der zu übersetzende Text ist leer.",
    ),
    "Idioma de destino no soportado.": (
        "Target language is not supported.",
        "Langue cible non prise en charge.",
        "不支持的目标语言。",
        "指定された翻訳先言語は非対応です。",
        "Idioma de destino não suportado.",
        "Zielsprache wird nicht unterstützt.",
    ),
    "Idioma de destino no válido.": (
        "Invalid target language.",
        "Langue cible invalide.",
        "目标语言无效。",
        "翻訳先の言語が無効です。",
        "Idioma de destino inválido.",
        "Ungültige Zielsprache.",
    ),
    "No se pudo generar voz para ese texto. Prueba con texto legible acorde al idioma seleccionado.": (
        "Could not generate speech for that text. Try readable text matching the selected language.",
        "Impossible de générer la voix pour ce texte. Essaie un texte lisible adapté à la langue choisie.",
        "无法为该文本生成语音。请尝试与所选语言匹配的可读文本。",
        "そのテキストの音声を生成できませんでした。選択した言語に合う読み上げ可能なテキストをお試しください。",
        "Não foi possível gerar voz para esse texto. Tente um texto legível compatível com o idioma escolhido.",
        "Für diesen Text konnte keine Sprache erzeugt werden. Verwende lesbaren Text passend zur gewählten Sprache.",
    ),
    "El servicio de texto a voz no responde temporalmente. Inténtalo de nuevo en unos momentos.": (
        "The text-to-speech service is temporarily unavailable. Please try again shortly.",
        "Le service de synthèse vocale est temporairement indisponible. Réessaie dans quelques instants.",
        "文字转语音服务暂时无响应，请稍后重试。",
        "音声合成サービスが一時的に応答していません。しばらくしてから再試行してください。",
        "O serviço de texto para voz não está respondendo no momento. Tente novamente em instantes.",
        "Der Text-zu-Sprache-Dienst antwortet vorübergehend nicht. Bitte gleich erneut versuchen.",
    ),
    "Falta una herramienta de sistema necesaria para procesar el audio.": (
        "A required system tool for audio processing is missing.",
        "Un outil système nécessaire au traitement audio est manquant.",
        "缺少处理音频所需的系统工具。",
        "音声処理に必要なシステムツールが見つかりません。",
        "Falta uma ferramenta de sistema necessária para processar o áudio.",
        "Ein erforderliches Systemwerkzeug für die Audiobearbeitung fehlt.",
    ),
    "El proceso de descarga o conversión de audio excedió el tiempo límite.": (
        "Audio download or conversion timed out.",
        "Le téléchargement ou la conversion audio a expiré.",
        "音频下载或转换超时。",
        "音声のダウンロードまたは変換がタイムアウトしました。",
        "O download ou conversão do áudio excedeu o tempo limite.",
        "Download oder Konvertierung des Audios hat das Zeitlimit überschritten.",
    ),
    "Un segmento de audio supera el límite permitido de 20 MB.": (
        "An audio segment exceeds the 20 MB limit.",
        "Un segment audio dépasse la limite autorisée de 20 Mo.",
        "单个音频分段超出了 20 MB 上限。",
        "音声セグメントが20 MBの上限を超えています。",
        "Um segmento de áudio excede o limite de 20 MB.",
        "Ein Audiosegment überschreitet das 20-MB-Limit.",
    ),
    "Debes indicar qué cambio quieres aplicar a la imagen.": (
        "You must specify what edit you want to apply to the image.",
        "Tu dois indiquer la modification à appliquer à l'image.",
        "请说明你要对图片进行的修改。",
        "画像に適用したい編集内容を指定してください。",
        "Você deve informar qual alteração deseja aplicar à imagem.",
        "Du musst angeben, welche Änderung am Bild vorgenommen werden soll.",
    ),
    "El texto está vacío (o solo contenía menciones).": (
        "The text is empty (or only contained mentions).",
        "Le texte est vide (ou ne contenait que des mentions).",
        "文本为空（或仅包含提及）。",
        "テキストが空です（またはメンションのみでした）。",
        "O texto está vazio (ou continha apenas menções).",
        "Der Text ist leer (oder enthielt nur Erwähnungen).",
    ),
    "Indica una `url` de YouTube o adjunta un `archivo` de audio/vídeo para transcribir.": (
        "Provide a YouTube `url` or attach an audio/video `archivo` to transcribe.",
        "Indique une `url` YouTube ou joins un `archivo` audio/vidéo à transcrire.",
        "请提供 YouTube `url` 或上传音视频 `archivo` 以进行转录。",
        "文字起こしするYouTubeの `url` または音声・動画の `archivo` を指定してください。",
        "Informe uma `url` do YouTube ou anexe um `archivo` de áudio/vídeo para transcrever.",
        "Gib eine YouTube-`url` an oder hänge eine Audio-/Videodatei (`archivo`) zum Transkribieren an.",
    ),
    "Código de idioma no válido. Usa un código ISO de 2 letras (ej. `es`, `en`, `fr`).": (
        "Invalid language code. Use a 2-letter ISO code (e.g. `es`, `en`, `fr`).",
        "Code langue invalide. Utilise un code ISO à 2 lettres (ex. `es`, `en`, `fr`).",
        "语言代码无效。请使用 2 位 ISO 代码（如 `es`、`en`、`fr`）。",
        "無効な言語コードです。2文字のISOコード（例: `es`, `en`, `fr`）を使用してください。",
        "Código de idioma inválido. Use um código ISO de 2 letras (ex. `es`, `en`, `fr`).",
        "Ungültiger Sprachcode. Verwende einen 2-stelligen ISO-Code (z. B. `es`, `en`, `fr`).",
    ),
    "No encontré ninguna imagen para editar. Adjunta una foto, indica una `url` o envía una imagen reciente en este canal.": (
        "No image found to edit. Attach a photo, provide a `url`, or send a recent image in this channel.",
        "Aucune image trouvée à modifier. Joins une photo, indique une `url` ou envoie une image récente dans ce salon.",
        "未找到可编辑的图片。请附加照片、提供 `url` 或在此频道发送近期图片。",
        "編集する画像が見つかりませんでした。写真を添付するか `url` を指定するか、このチャンネルの最新画像を用意してください。",
        "Nenhuma imagem encontrada para editar. Anexe uma foto, informe uma `url` ou envie uma imagem recente neste canal.",
        "Kein Bild zum Bearbeiten gefunden. Hänge ein Foto an, gib eine `url` an oder sende ein aktuelles Bild in diesem Kanal.",
    ),
    "No se pudo editar la imagen. Inténtalo de nuevo.": (
        "Could not edit the image. Please try again.",
        "Impossible de modifier l'image. Réessaie.",
        "无法编辑图片，请重试。",
        "画像を編集できませんでした。もう一度お試しください。",
        "Não foi possível editar a imagem. Tente novamente.",
        "Das Bild konnte nicht bearbeitet werden. Bitte erneut versuchen.",
    ),
    "No se pudo generar el audio TTS ahora mismo.": (
        "Could not generate TTS audio right now.",
        "Impossible de générer l'audio TTS pour le moment.",
        "暂时无法生成 TTS 语音。",
        "現在TTS音声を生成できません。",
        "Não foi possível gerar o áudio TTS agora.",
        "TTS-Audio konnte momentan nicht erzeugt werden.",
    ),
    "No se pudo completar la transcripción. Inténtalo de nuevo.": (
        "Could not complete the transcription. Please try again.",
        "Impossible de terminer la transcription. Réessaie.",
        "无法完成转录，请重试。",
        "文字起こしを完了できませんでした。もう一度お試しください。",
        "Não foi possível concluir a transcrição. Tente novamente.",
        "Die Transkription konnte nicht abgeschlossen werden. Bitte erneut versuchen.",
    ),
    "No se pudo traducir el texto ahora mismo.": (
        "Could not translate the text right now.",
        "Impossible de traduire le texte pour le moment.",
        "暂时无法翻译该文本。",
        "現在テキストを翻訳できません。",
        "Não foi possível traduzir o texto agora.",
        "Der Text konnte momentan nicht übersetzt werden.",
    ),
    "En `url` solo se admiten enlaces de YouTube. Para otros audios o vídeos, súbelos con `archivo`.": (
        "Only YouTube links are supported in `url`. Upload other audio/video via `archivo`.",
        "Seuls les liens YouTube sont acceptés dans `url`. Pour d'autres médias, utilise `archivo`.",
        "`url` 仅支持 YouTube 链接。其他音频或视频请通过 `archivo` 上传。",
        "`url` にはYouTubeリンクのみ対応しています。その他の音声・動画は `archivo` からアップロードしてください。",
        "Em `url` apenas links do YouTube são aceitos. Para outros áudios ou vídeos, envie por `archivo`.",
        "In `url` werden nur YouTube-Links unterstützt. Lade andere Audios/Videos über `archivo` hoch.",
    ),
    "Formato no soportado. Sube un archivo `.mp4`, `.mov`, `.webm`, `.mp3`, `.ogg`, `.wav` o `.m4a`.": (
        "Unsupported format. Upload a `.mp4`, `.mov`, `.webm`, `.mp3`, `.ogg`, `.wav`, or `.m4a` file.",
        "Format non pris en charge. Envoie un fichier `.mp4`, `.mov`, `.webm`, `.mp3`, `.ogg`, `.wav` ou `.m4a`.",
        "不支持的格式。请上传 `.mp4`、`.mov`、`.webm`、`.mp3`、`.ogg`、`.wav` 或 `.m4a` 文件。",
        "非対応の形式です。`.mp4`、`.mov`、`.webm`、`.mp3`、`.ogg`、`.wav`、`.m4a` をアップロードしてください。",
        "Formato não suportado. Envie um arquivo `.mp4`, `.mov`, `.webm`, `.mp3`, `.ogg`, `.wav` ou `.m4a`.",
        "Nicht unterstütztes Format. Lade `.mp4`, `.mov`, `.webm`, `.mp3`, `.ogg`, `.wav` oder `.m4a` hoch.",
    ),
    # ------------------------------------------------------------------
    # help_ui.py (/resumir)
    # ------------------------------------------------------------------
    "Resumen": ("Summary", "Résumé", "聊天摘要", "要約", "Resumo", "Zusammenfassung"),
    "Mensajes": ("Messages", "Messages", "消息数", "メッセージ数", "Mensagens", "Nachrichten"),
    "Periodo": ("Time span", "Période", "时间范围", "期間", "Período", "Zeitraum"),
    "No hay contenido para resumir.": (
        "There is no content to summarize.",
        "Il n'y a aucun contenu à résumer.",
        "没有可总结的内容。",
        "要約する内容がありません。",
        "Não há conteúdo para resumir.",
        "Es gibt keinen Inhalt zum Zusammenfassen.",
    ),
    "El comando `/resumir` solo se puede usar dentro de un servidor.": (
        "`/resumir` can only be used inside a server.",
        "La commande `/resumir` ne peut être utilisée que dans un serveur.",
        "`/resumir` 只能在服务器频道中使用。",
        "`/resumir` はサーバー内でのみ使用できます。",
        "O comando `/resumir` só pode ser usado dentro de um servidor.",
        "Der Befehl `/resumir` kann nur auf einem Server verwendet werden.",
    ),
    "No se encontró un canal de texto válido para resumir.": (
        "Could not find a valid text channel to summarize.",
        "Aucun salon textuel valide trouvé à résumer.",
        "未找到可总结的有效文本频道。",
        "要約できる有効なテキストチャンネルが見つかりませんでした。",
        "Não foi encontrado um canal de texto válido para resumir.",
        "Kein gültiger Textkanal zum Zusammenfassen gefunden.",
    ),
    "Solo puedes resumir canales que pertenezcan a este servidor.": (
        "You can only summarize channels belonging to this server.",
        "Tu ne peux résumer que des salons appartenant à ce serveur.",
        "只能总结当前服务器内的频道。",
        "このサーバーに属するチャンネルのみ要約できます。",
        "Você só pode resumir canais pertencentes a este servidor.",
        "Du kannst nur Kanäle dieses Servers zusammenfassen.",
    ),
    "No hay suficientes mensajes legibles en este canal para resumir (mínimo 2).": (
        "Not enough readable messages in this channel to summarize (minimum 2).",
        "Pas assez de messages lisibles dans ce salon pour faire un résumé (minimum 2).",
        "该频道中没有足够的可读消息可供总结（至少 2 条）。",
        "このチャンネルには要約に十分なメッセージがありません（最低2件）。",
        "Não há mensagens legíveis suficientes neste canal para resumir (mínimo 2).",
        "Nicht genügend lesbare Nachrichten zum Zusammenfassen (mindestens 2).",
    ),
    "No se pudo generar el resumen ahora mismo. Inténtalo de nuevo más tarde.": (
        "Could not generate the summary right now. Please try again later.",
        "Impossible de générer le résumé pour le moment. Réessaie plus tard.",
        "暂时无法生成摘要，请稍后再试。",
        "現在要約を生成できません。後ほど再試行してください。",
        "Não foi possível gerar o resumo agora. Tente novamente mais tarde.",
        "Die Zusammenfassung konnte gerade nicht erstellt werden. Bitte später erneut versuchen.",
    ),
    # ------------------------------------------------------------------
    # security/*: títulos, botones, selects, campos y mensajes
    # ------------------------------------------------------------------
    "Seguridad": ("Security", "Sécurité", "安全", "セキュリティ", "Segurança", "Sicherheit"),
    "Instalación de Seguridad": ("Security Setup", "Installation Sécurité", "安全安装向导", "セキュリティセットアップ", "Instalação de Segurança", "Sicherheitseinrichtung"),
    "Estado de Seguridad": ("Security Status", "État de la Sécurité", "安全状态", "セキュリティ状態", "Status de Segurança", "Sicherheitsstatus"),
    "Auditoría de Seguridad": ("Security Audit", "Audit de Sécurité", "安全审计", "セキュリティ監査", "Auditoria de Segurança", "Sicherheitsaudit"),
    "Búsqueda de Comandos": ("Command Search", "Recherche de commandes", "命令搜索", "コマンド検索", "Busca de Comandos", "Befehlssuche"),
    "IA de Seguridad": ("Security AI", "IA de Sécurité", "安全 AI", "セキュリティAI", "IA de Segurança", "Sicherheits-KI"),
    "Alertas de Seguridad": ("Security Alerts", "Alertes de Sécurité", "安全警报", "セキュリティアラート", "Alertas de Segurança", "Sicherheitswarnungen"),
    "Logs de Seguridad": ("Security Logs", "Logs de Sécurité", "安全日志", "セキュリティログ", "Logs de Segurança", "Sicherheits-Logs"),
    "Antinuke": ("Antinuke", "Antinuke", "反核爆保护", "アンチニューク", "Antinuke", "Antinuke"),
    "Antinuke Activado": ("Antinuke Enabled", "Antinuke activé", "反核爆已启用", "アンチニューク有効", "Antinuke Ativado", "Antinuke aktiviert"),
    "Antinuke Desactivado": ("Antinuke Disabled", "Antinuke désactivé", "反核爆已禁用", "アンチニューク無効", "Antinuke Desativado", "Antinuke deaktiviert"),
    "Antinuke Botkick": ("Antinuke Botkick", "Antinuke Botkick", "反核爆自动踢机器人", "アンチニュークBotキック", "Antinuke Botkick", "Antinuke-Botkick"),
    "Antinuke Revertir": ("Antinuke Revert", "Antinuke Restauration", "反核爆自动还原", "アンチニューク自動復元", "Antinuke Reverter", "Antinuke-Wiederherstellung"),
    "Castigo Antinuke": ("Antinuke Punishment", "Sanction Antinuke", "反核爆惩罚", "アンチニューク処罰", "Punição Antinuke", "Antinuke-Strafe"),
    "Castigo por Acción": ("Action Punishment", "Sanction par action", "按操作惩罚", "アクション別処罰", "Punição por Ação", "Strafe pro Aktion"),
    "Límite Antinuke": ("Antinuke Limit", "Limite Antinuke", "反核爆阈值", "アンチニューク上限", "Limite Antinuke", "Antinuke-Limit"),
    "Logs Antinuke": ("Antinuke Logs", "Logs Antinuke", "反核爆日志", "アンチニュークログ", "Logs Antinuke", "Antinuke-Logs"),
    "Mantenimiento Antinuke": ("Antinuke Maintenance", "Maintenance Antinuke", "反核爆维护模式", "アンチニュークメンテナンス", "Manutenção Antinuke", "Antinuke-Wartung"),
    "Modo Ataque": ("Attack Mode", "Mode Attaque", "攻击模式", "攻撃モード", "Modo Ataque", "Angriffsmodus"),
    "Perfil Antinuke": ("Antinuke Profile", "Profil Antinuke", "反核爆配置档", "アンチニュークプロファイル", "Perfil Antinuke", "Antinuke-Profil"),
    "Roles Antinuke": ("Antinuke Roles", "Rôles Antinuke", "反核爆身份组", "アンチニュークロール", "Cargos Antinuke", "Antinuke-Rollen"),
    "Rol de Alerta": ("Alert Role", "Rôle d'alerte", "警报身份组", "アラートロール", "Cargo de Alerta", "Warnrolle"),
    "Rol de alerta": ("Alert Role", "Rôle d'alerte", "警报身份组", "アラートロール", "Cargo de alerta", "Warnrolle"),
    "Rol de cuarentena": ("Quarantine Role", "Rôle de quarantaine", "隔离身份组", "隔離ロール", "Cargo de quarentena", "Quarantänerolle"),
    "Bypass de @everyone / @here": ("@everyone / @here Bypass", "Exception @everyone / @here", "@everyone / @here 白名单", "@everyone / @here バイパス", "Exceção de @everyone / @here", "@everyone / @here-Ausnahme"),
    "Bypass @everyone/@here": ("@everyone/@here Bypass", "Exception @everyone/@here", "@everyone/@here 豁免", "@everyone/@here バイパス", "Exceção @everyone/@here", "@everyone/@here-Ausnahme"),
    "Everyone Bypass": ("Everyone Bypass", "Exception Everyone", "全体提及豁免", "Everyoneバイパス", "Exceção Everyone", "Everyone-Ausnahme"),
    "Null — Accion de Antinuke": ("Null — Antinuke Action", "Null — Action Antinuke", "Null — 反核爆动作", "Null — アンチニューク対応", "Null — Ação do Antinuke", "Null — Antinuke-Aktion"),
    "Antinuke — Nombre del servidor revertido": ("Antinuke — Server Name Reverted", "Antinuke — Nom du serveur restauré", "反核爆 — 服务器名称已还原", "アンチニューク — サーバー名を復元", "Antinuke — Nome do servidor revertido", "Antinuke — Servername wiederhergestellt"),
    "Antinuke — Resumen post-incidente": ("Antinuke — Post-Incident Summary", "Antinuke — Résumé post-incident", "反核爆 — 事件后摘要", "アンチニューク — インシデント概要", "Antinuke — Resumo pós-incidente", "Antinuke — Vorfallszusammenfassung"),
    "Antiraid": ("Antiraid", "Antiraid", "反袭击保护", "アンチレイド", "Antiraid", "Antiraid"),
    "Antiraid Activado": ("Antiraid Enabled", "Antiraid activé", "反袭击已启用", "アンチレイド有効", "Antiraid Ativado", "Antiraid aktiviert"),
    "Antiraid Desactivado": ("Antiraid Disabled", "Antiraid désactivé", "反袭击已禁用", "アンチレイド無効", "Antiraid Desativado", "Antiraid deaktiviert"),
    "Antiraid Edad de Cuenta": ("Antiraid Account Age", "Antiraid Âge du compte", "反袭击账号年限", "アンチレイドアカウント日数", "Antiraid Idade da Conta", "Antiraid-Kontoalter"),
    "Antiraid Massjoin": ("Antiraid Mass Join", "Antiraid Arrivées massives", "反袭击批量加入", "アンチレイド大量参加", "Antiraid Entrada em Massa", "Antiraid-Massenbeitritt"),
    "Antiraid Sin Avatar": ("Antiraid No Avatar", "Antiraid Sans avatar", "反袭击无头像拦截", "アンチレイドアバターなし", "Antiraid Sem Avatar", "Antiraid Ohne Avatar"),
    "Castigo Antiraid": ("Antiraid Punishment", "Sanction Antiraid", "反袭击惩罚", "アンチレイド処罰", "Punição Antiraid", "Antiraid-Strafe"),
    "Logs Antiraid": ("Antiraid Logs", "Logs Antiraid", "反袭击日志", "アンチレイドログ", "Logs Antiraid", "Antiraid-Logs"),
    "Null — Accion de Antiraid": ("Null — Antiraid Action", "Null — Action Antiraid", "Null — 反袭击动作", "Null — アンチレイド対応", "Null — Ação do Antiraid", "Null — Antiraid-Aktion"),
    "Antiraid — Resumen post-incidente": ("Antiraid — Post-Incident Summary", "Antiraid — Résumé post-incident", "反袭击 — 事件后摘要", "アンチレイド — インシデント概要", "Antiraid — Resumo pós-incidente", "Antiraid — Vorfallszusammenfassung"),
    "Antiraid — Modo raid finalizado": ("Antiraid — Raid Mode Ended", "Antiraid — Mode raid terminé", "反袭击 — 袭击模式已结束", "アンチレイド — レイドモード終了", "Antiraid — Modo raid encerrado", "Antiraid — Raid-Modus beendet"),
    "Antiraid — Raid detectado": ("Antiraid — Raid Detected", "Antiraid — Raid détecté", "反袭击 — 检测到袭击", "アンチレイド — レイド検出", "Antiraid — Raid detectado", "Antiraid — Raid erkannt"),
    "Antiraid — Raid mitigado": ("Antiraid — Raid Mitigated", "Antiraid — Raid neutralisé", "反袭击 — 袭击已缓解", "アンチレイド — レイドを緩和", "Antiraid — Raid mitigado", "Antiraid — Raid eingedämmt"),
    "Antiraid — Cuenta bloqueada (sin avatar)": ("Antiraid — Account Blocked (No Avatar)", "Antiraid — Compte bloqué (sans avatar)", "反袭击 — 账号已拦截（无头像）", "アンチレイド — アカウントをブロック（アバターなし）", "Antiraid — Conta bloqueada (sem avatar)", "Antiraid — Konto blockiert (kein Avatar)"),
    "Antiraid — Cuenta bloqueada (edad minima)": ("Antiraid — Account Blocked (Min Age)", "Antiraid — Compte bloqué (âge min.)", "反袭击 — 账号已拦截（账号过新）", "アンチレイド — アカウントをブロック（作成日数不足）", "Antiraid — Conta bloqueada (idade mínima)", "Antiraid — Konto blockiert (Mindestalter)"),
    "Whitelist": ("Whitelist", "Liste blanche", "白名单", "ホワイトリスト", "Lista branca", "Whitelist"),
    "Whitelist Actualizada": ("Whitelist Updated", "Liste blanche mise à jour", "白名单已更新", "ホワイトリストを更新しました", "Lista branca atualizada", "Whitelist aktualisiert"),
    "Whitelist Limpiada": ("Whitelist Cleared", "Liste blanche vidée", "白名单已清空", "ホワイトリストをクリアしました", "Lista branca limpa", "Whitelist geleert"),
    "Whitelist Roles": ("Whitelist Roles", "Rôles en liste blanche", "白名单身份组", "ホワイトリストロール", "Cargos na lista branca", "Whitelist-Rollen"),
    "Whitelist de Filtros": ("Filter Whitelist", "Liste blanche des filtres", "过滤器白名单", "フィルターホワイトリスト", "Lista branca de filtros", "Filter-Whitelist"),
    "Whitelist de filtros": ("Filter Whitelist", "Liste blanche des filtres", "过滤器白名单", "フィルターホワイトリスト", "Lista branca de filtros", "Filter-Whitelist"),
    "Permisos de Whitelist": ("Whitelist Permissions", "Permissions de liste blanche", "白名单权限", "ホワイトリスト権限", "Permissões de lista branca", "Whitelist-Berechtigungen"),
    "Usuarios Trusted": ("Trusted Users", "Utilisateurs de confiance", "受信任用户", "信頼済みユーザー", "Usuários confiáveis", "Vertrauenswürdige Benutzer"),
    "Trusted": ("Trusted", "De confiance", "受信任", "信頼済み", "Confiáveis", "Vertrauenswürdig"),
    "Filtro": ("Filter", "Filtre", "过滤器", "フィルター", "Filtro", "Filter"),
    "Filtros": ("Filters", "Filtres", "过滤器", "フィルター", "Filtros", "Filter"),
    "Filtros de Contenido": ("Content Filters", "Filtres de contenu", "内容过滤器", "コンテンツフィルター", "Filtros de Conteúdo", "Inhaltsfilter"),
    "Filtro Antiscam": ("Anti-Scam Filter", "Filtre anti-arnaque", "反诈骗过滤器", "アンチスキャムフィルター", "Filtro Antiscam", "Anti-Scam-Filter"),
    "Filtro de Enlaces": ("Link Filter", "Filtre de liens", "链接过滤器", "リンクフィルター", "Filtro de Links", "Link-Filter"),
    "Filtro de Invitaciones": ("Invite Filter", "Filtre d'invitations", "邀请过滤器", "招待リンクフィルター", "Filtro de Convites", "Einladungsfilter"),
    "Antiscam": ("Anti-Scam", "Anti-arnaque", "反诈骗", "アンチスキャム", "Antiscam", "Anti-Scam"),
    "Anti-Scam": ("Anti-Scam", "Anti-arnaque", "反诈骗", "アンチスキャム", "Anti-Scam", "Anti-Scam"),
    "Anti-Enlaces": ("Anti-Links", "Anti-liens", "反外链", "アンチリンク", "Anti-Links", "Anti-Links"),
    "Anti-Invitaciones": ("Anti-Invites", "Anti-invitations", "反邀请", "アンチ招待", "Anti-Convites", "Anti-Einladungen"),
    "Dominios Permitidos": ("Allowed Domains", "Domaines autorisés", "允许的域名", "許可ドメイン", "Domínios Permitidos", "Erlaubte Domains"),
    "Dominios permitidos": ("Allowed Domains", "Domaines autorisés", "允许的域名", "許可ドメイン", "Domínios permitidos", "Erlaubte Domains"),
    "Palabras Bloqueadas": ("Blocked Words", "Mots bloqués", "屏蔽词", "禁止ワード", "Palavras Bloqueadas", "Blockierte Wörter"),
    "Palabras prohibidas": ("Blocked Words", "Mots interdits", "违禁词", "禁止ワード", "Palavras proibidas", "Verbotene Wörter"),
    "Logs de Filtros": ("Filter Logs", "Logs des filtres", "过滤器日志", "フィルターログ", "Logs de Filtros", "Filter-Logs"),
    "Solo Imágenes": ("Images Only", "Images uniquement", "仅限图片", "画像専用", "Somente Imagens", "Nur Bilder"),
    "Canales solo imágenes": ("Image-Only Channels", "Salons images uniquement", "仅图片频道", "画像専用チャンネル", "Canais somente imagens", "Nur-Bild-Kanäle"),
    "Mensaje bloqueado": ("Message Blocked", "Message bloqué", "消息已拦截", "メッセージをブロックしました", "Mensagem bloqueada", "Nachricht blockiert"),
    "Verificación": ("Verification", "Vérification", "验证", "認証", "Verificação", "Verifizierung"),
    "Verificarme": ("Verify Me", "Me vérifier", "立即验证", "認証する", "Verificar-me", "Verifizieren"),
    "Verificación Configurada": ("Verification Configured", "Vérification configurée", "验证已配置", "認証を設定しました", "Verificação Configurada", "Verifizierung konfiguriert"),
    "Verificación Desactivada": ("Verification Disabled", "Vérification désactivée", "验证已禁用", "認証を無効にしました", "Verificação Desativada", "Verifizierung deaktiviert"),
    "Verificación Eliminada": ("Verification Removed", "Vérification supprimée", "验证已移除", "認証を削除しました", "Verificação Removida", "Verifizierung entfernt"),
    "Verificación completada": ("Verification Complete", "Vérification terminée", "验证完成", "認証が完了しました", "Verificação concluída", "Verifizierung abgeschlossen"),
    "Verificación fallida": ("Verification Failed", "Échec de la vérification", "验证失败", "認証に失敗しました", "Falha na verificação", "Verifizierung fehlgeschlagen"),
    "Miembro verificado": ("Member Verified", "Membre vérifié", "成员已验证", "メンバーを認証しました", "Membro verificado", "Mitglied verifiziert"),
    "Panel Enviado": ("Panel Sent", "Panneau envoyé", "面板已发送", "パネルを送信しました", "Painel Enviado", "Panel gesendet"),
    "AutoResponder": ("AutoResponder", "Réponse auto", "自动回复", "自動応答", "AutoResponder", "AutoResponder"),
    "Auto-Respuestas": ("Auto-Responses", "Réponses automatiques", "自动回复", "自動応答", "Autorrespostas", "Auto-Antworten"),
    "AutoResponder Agregado": ("AutoResponder Added", "Réponse auto ajoutée", "自动回复已添加", "自動応答を追加しました", "AutoResponder Adicionado", "AutoResponder hinzugefügt"),
    "AutoResponder Editado": ("AutoResponder Edited", "Réponse auto modifiée", "自动回复已编辑", "自動応答を編集しました", "AutoResponder Editado", "AutoResponder bearbeitet"),
    "AutoResponder Eliminado": ("AutoResponder Deleted", "Réponse auto supprimée", "自动回复已删除", "自動応答を削除しました", "AutoResponder Removido", "AutoResponder gelöscht"),
    "AutoResponder Limpiado": ("AutoResponder Cleared", "Réponses auto vidées", "自动回复已清空", "自動応答をクリアしました", "AutoResponder Limpo", "AutoResponder geleert"),
    "AutoRole": ("AutoRole", "Rôle auto", "自动身份组", "自動ロール", "AutoRole", "AutoRole"),
    "Autoroles": ("AutoRoles", "Rôles automatiques", "自动身份组", "自動ロール", "Autoroles", "Auto-Rollen"),
    "AutoRole Actualizado": ("AutoRole Updated", "Rôle auto mis à jour", "自动身份组已更新", "自動ロールを更新しました", "AutoRole Atualizado", "AutoRole aktualisiert"),
    "AutoRole Limpiado": ("AutoRole Cleared", "Rôles auto vidés", "自动身份组已清空", "自動ロールをクリアしました", "AutoRole Limpo", "AutoRole geleert"),
    "Permisos": ("Permissions", "Permissions", "权限", "権限", "Permissões", "Berechtigungen"),
    "Permisos Virtuales": ("Virtual Permissions", "Permissions virtuelles", "虚拟权限", "仮想権限", "Permissões Virtuais", "Virtuelle Berechtigungen"),
    "Permisos virtuales": ("Virtual Permissions", "Permissions virtuelles", "虚拟权限", "仮想権限", "Permissões virtuais", "Virtuelle Berechtigungen"),
    "Permisos Limpiados": ("Permissions Cleared", "Permissions effacées", "权限已清空", "権限をクリアしました", "Permissões Limpas", "Berechtigungen gelöscht"),
    "Permisos Efectivos": ("Effective Permissions", "Permissions effectives", "生效权限", "有効な権限", "Permissões Efetivas", "Effektive Berechtigungen"),
    "Catálogo de Permisos Virtuales": ("Virtual Permissions Catalog", "Catalogue des permissions virtuelles", "虚拟权限目录", "仮想権限カタログ", "Catálogo de Permissões Virtuais", "Katalog virtueller Berechtigungen"),
    "Skeleton": ("Skeleton", "Skeleton", "架构快照", "スケルトン", "Skeleton", "Skeleton"),
    "Skeleton Rebuild": ("Skeleton Rebuild", "Reconstruction Skeleton", "架构重建", "スケルトン再構築", "Reconstrução Skeleton", "Skeleton-Wiederaufbau"),
    "Skeleton Activo": ("Active Snapshot", "Snapshot actif", "当前激活快照", "有効なスナップショット", "Snapshot Ativo", "Aktiver Snapshot"),
    "Skeleton Actualizado": ("Snapshot Updated", "Snapshot mis à jour", "快照已更新", "スナップショットを更新しました", "Snapshot Atualizado", "Snapshot aktualisiert"),
    "Skeleton Eliminado": ("Snapshot Deleted", "Snapshot supprimé", "快照已删除", "スナップショットを削除しました", "Snapshot Excluído", "Snapshot gelöscht"),
    "Skeleton Limpiado": ("Snapshots Cleared", "Snapshots vidés", "快照已清空", "スナップショットを全削除しました", "Snapshots Limpos", "Snapshots geleert"),
    "Skeleton Purgado": ("Snapshots Pruned", "Snapshots purgés", "旧快照已清理", "古いスナップショットを整理しました", "Snapshots Purgados", "Snapshots bereinigt"),
    "Snapshots": ("Snapshots", "Snapshots", "快照", "スナップショット", "Snapshots", "Snapshots"),
    "Rol Asignado": ("Role Assigned", "Rôle attribué", "身份组已分配", "ロールを付与しました", "Cargo Atribuído", "Rolle zugewiesen"),
    "Rol Creado": ("Role Created", "Rôle créé", "身份组已创建", "ロールを作成しました", "Cargo Criado", "Rolle erstellt"),
    "Rol Eliminado": ("Role Deleted", "Rôle supprimé", "身份组已删除", "ロールを削除しました", "Cargo Excluído", "Rolle gelöscht"),
    "Rol Retirado": ("Role Removed", "Rôle retiré", "身份组已移除", "ロールを剥奪しました", "Cargo Removido", "Rolle entfernt"),
    "Operación Masiva de Roles": ("Mass Role Operation", "Opération massive de rôles", "批量身份组操作", "ロール一括操作", "Operação em Massa de Cargos", "Massenrollen-Vorgang"),
    "Solo propietario": ("Owner Only", "Propriétaire uniquement", "仅限所有者", "所有者限定", "Somente proprietário", "Nur Besitzer"),
    # Botones y selects de seguridad
    "Confirmar": ("Confirm", "Confirmer", "确认", "確認", "Confirmar", "Bestätigen"),
    "Cancelar": ("Cancel", "Annuler", "取消", "キャンセル", "Cancelar", "Abbrechen"),
    "Cerrar": ("Close", "Fermer", "关闭", "閉じる", "Fechar", "Schließen"),
    "Aplicar recomendado": ("Apply Recommended", "Appliquer recommandé", "应用推荐配置", "推奨設定を適用", "Aplicar recomendado", "Empfohlenes anwenden"),
    "Guardar Snapshot": ("Save Snapshot", "Enregistrer Snapshot", "保存快照", "スナップショット保存", "Salvar Snapshot", "Snapshot speichern"),
    "Toggle Antinuke": ("Toggle Antinuke", "Basculer Antinuke", "切换反核爆", "アンチニューク切替", "Alternar Antinuke", "Antinuke umschalten"),
    "Toggle Antiraid": ("Toggle Antiraid", "Basculer Antiraid", "切换反袭击", "アンチレイド切替", "Alternar Antiraid", "Antiraid umschalten"),
    "Toggle Filtros": ("Toggle Filters", "Basculer Filtres", "切换过滤器", "フィルター切替", "Alternar Filtros", "Filter umschalten"),
    "Activar/Desactivar": ("Enable/Disable", "Activer/Désactiver", "启用/禁用", "有効/無効", "Ativar/Desativar", "Aktivieren/Deaktivieren"),
    "Antibot": ("Anti-Bot", "Anti-bot", "防恶意机器人", "アンチBot", "Antibot", "Anti-Bot"),
    "Revertir": ("Revert", "Restaurer", "自动还原", "自動復元", "Reverter", "Wiederherstellen"),
    "DM Owner": ("DM Owner", "MP Propriétaire", "私信服主", "所有者へDM", "DM ao Dono", "DM an Besitzer"),
    "Mantenimiento": ("Maintenance", "Maintenance", "维护模式", "メンテナンス", "Manutenção", "Wartung"),
    "Limpiar Ataque": ("Clear Attack", "Effacer attaque", "清除攻击状态", "攻撃状態を解除", "Limpar Ataque", "Angriff zurücksetzen"),
    "Mass Join": ("Mass Join", "Arrivées massives", "批量加入", "大量参加", "Entrada em Massa", "Massenbeitritt"),
    "Edad Minima": ("Min Account Age", "Âge minimum", "最低账号天数", "最小アカウント日数", "Idade Mínima", "Mindestalter"),
    "Sin Avatar": ("No Avatar", "Sans avatar", "无头像", "アバターなし", "Sem Avatar", "Ohne Avatar"),
    "Activar Todo": ("Enable All", "Tout activer", "全部启用", "すべて有効化", "Ativar Tudo", "Alle aktivieren"),
    "Limpiar Raid": ("Clear Raid", "Effacer raid", "清除袭击状态", "レイド状態を解除", "Limpar Raid", "Raid zurücksetzen"),
    "Perfil Defecto (recomendado)": ("Default Profile (recommended)", "Profil par défaut (recommandé)", "默认配置（推荐）", "デフォルトプロファイル（推奨）", "Perfil Padrão (recomendado)", "Standardprofil (empfohlen)"),
    "Perfil Estricto": ("Strict Profile", "Profil strict", "严格配置", "厳格プロファイル", "Perfil Estrito", "Strenges Profil"),
    "Perfil Permisivo": ("Permissive Profile", "Profil permissif", "宽松配置", "緩和プロファイル", "Perfil Permissivo", "Tolerantes Profil"),
    "Equilibrio entre protección y operación diaria": (
        "Balanced protection and daily operations",
        "Équilibre entre protection et gestion quotidienne",
        "兼顾安全防护与日常管理",
        "保護と日常運用のバランス",
        "Equilíbrio entre proteção e operação diária",
        "Balance zwischen Schutz und täglichem Betrieb",
    ),
    "Tolerancia mínima ante cambios masivos": (
        "Minimal tolerance for mass changes",
        "Tolérance minimale face aux changements massifs",
        "对批量改动保持最低容忍度",
        "大量変更に対する最小許容度",
        "Tolerância mínima para mudanças em massa",
        "Minimale Toleranz für Massenänderungen",
    ),
    "Límites más amplios para equipos grandes": (
        "Higher limits for large staff teams",
        "Limites plus larges pour grandes équipes",
        "适合大型管理团队的更宽松阈值",
        "大規模チーム向けの緩やかな上限",
        "Limites mais amplos para equipes grandes",
        "Großzügigere Limits für große Teams",
    ),
    "Seleccionar perfil de Antinuke": ("Select Antinuke profile", "Sélectionner le profil Antinuke", "选择反核爆配置档", "アンチニュークプロファイルを選択", "Selecionar perfil do Antinuke", "Antinuke-Profil auswählen"),
    "Seleccionar perfil de Antinuke...": ("Select Antinuke profile...", "Sélectionner le profil Antinuke...", "选择反核爆配置档…", "アンチニュークプロファイルを選択…", "Selecionar perfil do Antinuke...", "Antinuke-Profil auswählen..."),
    "Seleccionar castigo global...": ("Select global punishment...", "Sélectionner la sanction globale...", "选择全局惩罚…", "全体の処罰を選択…", "Selecionar punição global...", "Globale Strafe auswählen..."),
    "Seleccionar penalizacion de Antiraid...": ("Select Antiraid penalty...", "Sélectionner la sanction Antiraid...", "选择反袭击处罚…", "アンチレイド処罰を選択…", "Selecionar penalidade do Antiraid...", "Antiraid-Strafe auswählen..."),
    "Umbrales minimos (1)": ("Minimum thresholds (1)", "Seuils minimaux (1)", "最低阈值 (1)", "最小しきい値 (1)", "Limites mínimos (1)", "Mindestschwellen (1)"),
    "Perfil equilibrado": ("Balanced profile", "Profil équilibré", "平衡配置", "バランス型プロファイル", "Perfil equilibrado", "Ausgewogenes Profil"),
    "Umbrales mas holgados": ("Relaxed thresholds", "Seuils plus souples", "宽松阈值", "緩やかしきい値", "Limites mais folgados", "Lockerere Schwellen"),
    "Banear al infractor": ("Ban the offender", "Bannir l'auteur", "封禁违规者", "違反者をBAN", "Banir o infrator", "Täter bannen"),
    "Banear permanentemente": ("Ban permanently", "Bannir définitivement", "永久封禁", "永久BAN", "Banir permanentemente", "Dauerhaft bannen"),
    "Expulsar del servidor": ("Kick from server", "Expulser du serveur", "踢出服务器", "サーバーからキック", "Expulsar do servidor", "Vom Server kicken"),
    "Quitar todos los roles": ("Strip all roles", "Retirer tous les rôles", "移除所有身份组", "全ロールを剥奪", "Remover todos os cargos", "Alle Rollen entfernen"),
    "Aislar con rol cuarentena": ("Isolate with quarantine role", "Isoler avec le rôle quarantaine", "赋予隔离身份组", "隔離ロールで制限", "Isolar com cargo de quarentena", "Mit Quarantänerolle isolieren"),
    "Aislar temporalmente (timeout)": ("Timeout temporarily", "Exclure temporairement (timeout)", "临时禁言 (Timeout)", "一時タイムアウト", "Silenciar temporariamente (timeout)", "Vorübergehendes Timeout"),
    "Ingresa el código mostrado arriba": ("Enter the code shown above", "Saisis le code affiché ci-dessus", "输入上方显示的验证码", "上に表示されたコードを入力", "Digite o código exibido acima", "Gib den oben angezeigten Code ein"),
    # Textos y campos de seguridad
    "Resumen consolidado de todos los módulos de seguridad de **Null**.": (
        "Consolidated overview of all **Null** security modules.",
        "Résumé consolidé de tous les modules de sécurité de **Null**.",
        "**Null** 所有安全模块的综合概览。",
        "**Null** の全セキュリティモジュールの統合概要です。",
        "Resumo consolidado de todos os módulos de segurança do **Null**.",
        "Konsolidierte Übersicht aller Sicherheitsmodule von **Null**.",
    ),
    "Estado de asistencia IA para antiscam, auditorías y resúmenes de incidentes.": (
        "AI assistance status for anti-scam, audits, and incident summaries.",
        "État de l'assistance IA pour l'anti-arnaque, les audits et les résumés d'incidents.",
        "反诈骗、安全审计与事件摘要的 AI 辅助状态。",
        "アンチスキャム・監査・インシデント要約のAI支援状態です。",
        "Status da assistência de IA para antiscam, auditorias e resumos de incidentes.",
        "Status der KI-Unterstützung für Anti-Scam, Audits und Vorfallszusammenfassungen.",
    ),
    "Estado actual de la protección de contenido.": (
        "Current content protection status.",
        "État actuel de la protection du contenu.",
        "当前内容保护状态。",
        "現在のコンテンツ保護状態です。",
        "Status atual da proteção de conteúdo.",
        "Aktueller Status des Inhaltsschutzes.",
    ),
    "Roles asignados automáticamente al ingresar al servidor.": (
        "Roles automatically assigned upon joining the server.",
        "Rôles attribués automatiquement à l'arrivée sur le serveur.",
        "加入服务器时自动分配的身份组。",
        "サーバー参加時に自動付与されるロールです。",
        "Cargos atribuídos automaticamente ao entrar no servidor.",
        "Rollen, die beim Beitritt automatisch zugewiesen werden.",
    ),
    "No hay auto-respuestas configuradas.": (
        "No auto-responses configured.",
        "Aucune réponse automatique configurée.",
        "未配置自动回复。",
        "自動応答は設定されていません。",
        "Não há autorrespostas configuradas.",
        "Keine Auto-Antworten konfiguriert.",
    ),
    "Configuración actual del sistema de verificación.": (
        "Current verification system settings.",
        "Configuration actuelle du système de vérification.",
        "当前验证系统配置。",
        "現在の認証システム設定です。",
        "Configuração atual do sistema de verificação.",
        "Aktuelle Einstellungen des Verifizierungssystems.",
    ),
    "El sistema de verificación no está configurado en este servidor.": (
        "Verification is not configured on this server.",
        "Le système de vérification n'est pas configuré sur ce serveur.",
        "此服务器尚未配置验证系统。",
        "このサーバーでは認証システムが設定されていません。",
        "O sistema de verificação não está configurado neste servidor.",
        "Das Verifizierungssystem ist auf diesem Server nicht eingerichtet.",
    ),
    "El sistema de verificación no está activo en este servidor.": (
        "Verification is not enabled on this server.",
        "Le système de vérification n'est pas actif sur ce serveur.",
        "此服务器未启用验证系统。",
        "このサーバーでは認証システムが無効です。",
        "O sistema de verificação não está ativo neste servidor.",
        "Das Verifizierungssystem ist auf diesem Server nicht aktiv.",
    ),
    "Ya estás verificado en este servidor.": (
        "You are already verified on this server.",
        "Tu es déjà vérifié sur ce serveur.",
        "你已在此服务器完成验证。",
        "このサーバーではすでに認証済みです。",
        "Você já está verificado neste servidor.",
        "Du bist auf diesem Server bereits verifiziert.",
    ),
    "Código incorrecto. Inténtalo nuevamente.": (
        "Incorrect code. Please try again.",
        "Code incorrect. Réessaie.",
        "验证码错误，请重试。",
        "コードが正しくありません。もう一度お試しください。",
        "Código incorreto. Tente novamente.",
        "Falscher Code. Bitte erneut versuchen.",
    ),
    "Este panel solo funciona dentro de un servidor.": (
        "This panel only works inside a server.",
        "Ce panneau ne fonctionne que dans un serveur.",
        "此面板只能在服务器内使用。",
        "このパネルはサーバー内でのみ動作します。",
        "Este painel só funciona dentro de um servidor.",
        "Dieses Panel funktioniert nur auf einem Server.",
    ),
    "No fue posible identificar tu perfil en este servidor.": (
        "Could not identify your profile in this server.",
        "Impossible d'identifier ton profil sur ce serveur.",
        "无法识别你在此服务器的个人资料。",
        "このサーバーでのプロフィールを特定できませんでした。",
        "Não foi possível identificar seu perfil neste servidor.",
        "Dein Profil auf diesem Server konnte nicht identifiziert werden.",
    ),
    "Solo el autor del comando puede usar estos controles.": (
        "Only the command author can use these controls.",
        "Seul l'auteur de la commande peut utiliser ces contrôles.",
        "只有命令执行者才能使用这些控件。",
        "これらの操作はコマンド実行者のみ使用できます。",
        "Apenas o autor do comando pode usar estes controles.",
        "Nur der Befehlsautor kann diese Steuerelemente nutzen.",
    ),
    "Solo el autor del comando puede confirmar esta acción.": (
        "Only the command author can confirm this action.",
        "Seul l'auteur de la commande peut confirmer cette action.",
        "只有命令执行者才能确认此操作。",
        "この操作を確認できるのはコマンド実行者のみです。",
        "Apenas o autor do comando pode confirmar esta ação.",
        "Nur der Befehlsautor kann diese Aktion bestätigen.",
    ),
    "Solo el autor del comando puede usar este panel.": (
        "Only the command author can use this panel.",
        "Seul l'auteur de la commande peut utiliser ce panneau.",
        "只有命令执行者才能使用此面板。",
        "このパネルを使用できるのはコマンド実行者のみです。",
        "Apenas o autor do comando pode usar este painel.",
        "Nur der Befehlsautor kann dieses Panel verwenden.",
    ),
    "No hay snapshots guardados para este servidor.": (
        "No snapshots saved for this server.",
        "Aucun snapshot enregistré pour ce serveur.",
        "此服务器尚无已保存的快照。",
        "このサーバーには保存されたスナップショットがありません。",
        "Não há snapshots salvos para este servidor.",
        "Keine Snapshots für diesen Server gespeichert.",
    ),
    "Modo raid limpiado.": (
        "Raid mode cleared.",
        "Mode raid réinitialisé.",
        "已清除袭击模式。",
        "レイドモードを解除しました。",
        "Modo raid limpo.",
        "Raid-Modus zurückgesetzt.",
    ),
    "La ventana de modo raid expiro y el servidor volvio a estado normal.": (
        "The raid mode window expired and the server returned to normal.",
        "La fenêtre de mode raid a expiré et le serveur est revenu à la normale.",
        "袭击模式窗口已结束，服务器恢复正常状态。",
        "レイドモード期間が終了し、サーバーは通常状態に戻りました。",
        "A janela do modo raid expirou e o servidor voltou ao normal.",
        "Das Raid-Modus-Fenster ist abgelaufen und der Server ist wieder im Normalzustand.",
    ),
    "Protección Antiraid **activada**.": (
        "Antiraid protection **enabled**.",
        "Protection Antiraid **activée**.",
        "反袭击保护已**启用**。",
        "アンチレイド保護を**有効化**しました。",
        "Proteção Antiraid **ativada**.",
        "Antiraid-Schutz **aktiviert**.",
    ),
    "Protección Antiraid **desactivada**.": (
        "Antiraid protection **disabled**.",
        "Protection Antiraid **désactivée**.",
        "反袭击保护已**禁用**。",
        "アンチレイド保護を**無効化**しました。",
        "Proteção Antiraid **desativada**.",
        "Antiraid-Schutz **deaktiviert**.",
    ),
    "Verificación **desactivada**.": (
        "Verification **disabled**.",
        "Vérification **désactivée**.",
        "验证已**禁用**。",
        "認証を**無効化**しました。",
        "Verificação **desativada**.",
        "Verifizierung **deaktiviert**.",
    ),
    "Modo mantenimiento **finalizado**.": (
        "Maintenance mode **ended**.",
        "Mode maintenance **terminé**.",
        "维护模式已**结束**。",
        "メンテナンスモードを**終了**しました。",
        "Modo de manutenção **finalizado**.",
        "Wartungsmodus **beendet**.",
    ),
    # Nombres de campos de embeds en seguridad y moderación
    "Estado general": ("General Status", "État général", "总体状态", "全体ステータス", "Status geral", "Allgemeiner Status"),
    "Protecciones": ("Protections", "Protections", "防护模块", "保護機能", "Proteções", "Schutzfunktionen"),
    "Control de acceso": ("Access Control", "Contrôle d'accès", "访问控制", "アクセス制御", "Controle de acesso", "Zugriffskontrolle"),
    "Verificación y Skeleton": ("Verification & Skeleton", "Vérification et Skeleton", "验证与架构快照", "認証とスケルトン", "Verificação e Skeleton", "Verifizierung & Skeleton"),
    "Automatización e IA": ("Automation & AI", "Automatisation et IA", "自动化与 AI", "自動化とAI", "Automação e IA", "Automatisierung & KI"),
    "Acción": ("Action", "Action", "操作", "アクション", "Ação", "Aktion"),
    "Accion": ("Action", "Action", "操作", "アクション", "Ação", "Aktion"),
    "Acción Anti-Scam": ("Anti-Scam Action", "Action anti-arnaque", "反诈骗动作", "アンチスキャム対応", "Ação Anti-Scam", "Anti-Scam-Aktion"),
    "Actor": ("Actor", "Acteur", "执行者", "実行者", "Autor", "Akteur"),
    "Canal de logs": ("Log Channel", "Salon de logs", "日志频道", "ログチャンネル", "Canal de logs", "Log-Kanal"),
    "Canal del panel": ("Panel Channel", "Salon du panneau", "面板频道", "パネルチャンネル", "Canal do painel", "Panel-Kanal"),
    "Cantidad": ("Count", "Quantité", "数量", "件数", "Quantidade", "Anzahl"),
    "Castigo": ("Punishment", "Sanction", "惩罚", "処罰", "Punição", "Strafe"),
    "Consulta": ("Query", "Requête", "查询", "検索語", "Consulta", "Abfrage"),
    "Contenido": ("Content", "Contenu", "内容", "内容", "Conteúdo", "Inhalt"),
    "Denegados": ("Denied", "Refusés", "已拒绝", "拒否済み", "Negados", "Verweigert"),
    "Duración": ("Duration", "Durée", "时长", "期間", "Duração", "Dauer"),
    "Efectivos": ("Effective", "Effectifs", "生效权限", "有効権限", "Efetivos", "Effektiv"),
    "Estado": ("Status", "État", "状态", "ステータス", "Estado", "Status"),
    "Estructura": ("Structure", "Structure", "结构", "構造", "Estrutura", "Struktur"),
    "Exento global": ("Global Exempt", "Exemption globale", "全局豁免", "全体免除", "Isento global", "Global ausgenommen"),
    "Extracto": ("Excerpt", "Extrait", "摘录", "抜粋", "Trecho", "Auszug"),
    "Formato": ("Format", "Format", "格式", "形式", "Formato", "Format"),
    "Miembro": ("Member", "Membre", "成员", "メンバー", "Membro", "Mitglied"),
    "Moderador": ("Moderator", "Modérateur", "版主", "モデレーター", "Moderador", "Moderator"),
    "Modo": ("Mode", "Mode", "模式", "モード", "Modo", "Modus"),
    "Motivo": ("Reason", "Motif", "原因", "理由", "Motivo", "Grund"),
    "Objetivo": ("Target", "Cible", "目标", "対象", "Alvo", "Ziel"),
    "Opciones": ("Options", "Options", "选项", "オプション", "Opções", "Optionen"),
    "Permisos disponibles": ("Available Permissions", "Permissions disponibles", "可用权限", "利用可能な権限", "Permissões disponíveis", "Verfügbare Berechtigungen"),
    "Permitidos": ("Allowed", "Autorisés", "已允许", "許可済み", "Permitidos", "Erlaubt"),
    "Presets": ("Presets", "Préréglages", "预设", "プリセット", "Predefinições", "Voreinstellungen"),
    "Proveedores": ("Providers", "Fournisseurs", "服务商", "プロバイダー", "Provedores", "Anbieter"),
    "Responder citando": ("Reply Mention", "Répondre en citant", "引用回复", "返信で引用", "Responder citando", "Als Antwort zitieren"),
    "Respuesta": ("Response", "Réponse", "回复内容", "応答内容", "Resposta", "Antwort"),
    "Rol no verificado": ("Unverified Role", "Rôle non vérifié", "未验证身份组", "未認証ロール", "Cargo não verificado", "Unverifizierte Rolle"),
    "Rol verificado": ("Verified Role", "Rôle vérifié", "已验证身份组", "認証済みロール", "Cargo verificado", "Verifizierte Rolle"),
    "Roles exentos": ("Exempt Roles", "Rôles exemptés", "豁免身份组", "除外ロール", "Cargos isentos", "Ausgenommene Rollen"),
    "Tamaño": ("Size", "Taille", "大小", "サイズ", "Tamanho", "Größe"),
    "Válido en ataque": ("Valid During Attack", "Valide en attaque", "攻击期间有效", "攻撃中も有効", "Válido em ataque", "Gültig bei Angriff"),
    "Mencionable": ("Mentionable", "Mentionnable", "可提及", "メンション可能", "Mencionável", "Erwähnbar"),
    "Separado": ("Hoisted", "Affiché séparément", "单独显示", "別表示", "Separado", "Getrennt angezeigt"),
    "Gestionado": ("Managed", "Géré", "托管", "外部管理", "Gerenciado", "Verwaltet"),
    "Bots": ("Bots", "Bots", "机器人", "ボット", "Bots", "Bots"),
    "Autor": ("Author", "Auteur", "作者", "作成者", "Autor", "Autor"),
    "Configurar servidor · Null": (
        "Configure Server · Null",
        "Configurer le serveur · Null",
        "配置服务器 · Null",
        "サーバー設定 · Null",
        "Configurar servidor · Null",
        "Server konfigurieren · Null",
    ),
    "Idioma del servidor": (
        "Server language",
        "Langue du serveur",
        "服务器语言",
        "サーバーの言語",
        "Idioma do servidor",
        "Serversprache",
    ),
    "Se aplica a mensajes, comandos, pasos CoT y respuestas de la IA": (
        "Applies to messages, commands, CoT steps, and AI replies",
        "S'applique aux messages, commandes, étapes CoT et réponses IA",
        "适用于消息、命令、思维链步骤与 AI 回复",
        "メッセージ、コマンド、CoT手順、AI応答に適用されます",
        "Aplica-se a mensagens, comandos, etapas CoT e respostas da IA",
        "Gilt für Nachrichten, Befehle, CoT-Schritte und KI-Antworten",
    ),
    "Elige el idioma del servidor": (
        "Choose the server language",
        "Choisis la langue du serveur",
        "选择服务器语言",
        "サーバーの言語を選択",
        "Escolha o idioma do servidor",
        "Wähle die Serversprache",
    ),
    "Prefijo de comandos de texto": (
        "Text command prefix",
        "Préfixe des commandes texte",
        "文本命令前缀",
        "テキストコマンドのプレフィックス",
        "Prefixo de comandos de texto",
        "Präfix für Textbefehle",
    ),
    "Entre 1 y 5 caracteres sin espacios ni @<> (ej. ., !, ?)": (
        "1 to 5 chars without spaces or @<> (e.g. ., !, ?)",
        "1 à 5 caractères sans espaces ni @<> (ex. ., !, ?)",
        "1 到 5 个字符，不含空格或 @<>（例如 .、!、?）",
        "スペースや @<> を除く 1〜5 文字（例: .、!、?）",
        "Entre 1 e 5 caracteres sem espaços nem @<> (ex. ., !, ?)",
        "1 bis 5 Zeichen ohne Leerzeichen oder @<> (z. B. ., !, ?)",
    ),
    "Ej. . o !": (
        "E.g. . or !",
        "Ex. . ou !",
        "例如 . 或 !",
        "例: . または !",
        "Ex. . ou !",
        "Z. B. . oder !",
    ),
}

# Etiquetas en negrita (`**Etiqueta:**` o `**Etiqueta**:`) presentes en descripciones y campos.
_BOLD_LABELS: dict[str, TransTuple] = {
    "Acción": ("Action", "Action", "操作", "アクション", "Ação", "Aktion"),
    "Activo": ("Active", "Actif", "状态", "有効", "Ativo", "Aktiv"),
    "Actualizado": ("Updated", "Mis à jour", "更新于", "更新日時", "Atualizado", "Aktualisiert"),
    "Advertencias acumuladas": ("Total Warnings", "Avertissements cumulés", "累计警告", "累計警告数", "Advertências acumuladas", "Gesamtverwarnungen"),
    "Aislamiento actualizado": ("Timeout Updated", "Exclusion mise à jour", "禁言已更新", "タイムアウト更新", "Silenciamento atualizado", "Timeout aktualisiert"),
    "Aislamiento aplicado": ("Timeout Applied", "Exclusion appliquée", "已应用禁言", "タイムアウト適用", "Silenciamento aplicado", "Timeout angewendet"),
    "Alertas DM owner": ("Owner DM Alerts", "Alertes MP propriétaire", "服主私信警报", "所有者DMアラート", "Alertas DM ao dono", "Besitzer-DM-Warnungen"),
    "Apodo": ("Nickname", "Pseudo", "昵称", "ニックネーム", "Apelido", "Spitzname"),
    "Autor": ("Author", "Auteur", "作者", "作成者", "Autor", "Autor"),
    "Aviso": ("Notice", "Avis", "通知", "通知", "Aviso", "Hinweis"),
    "Aviso por MD": ("DM Notice", "Avis par MP", "私信通知", "DM通知", "Aviso por DM", "DM-Hinweis"),
    "Bots": ("Bots", "Bots", "机器人", "ボット", "Bots", "Bots"),
    "Bots detectados": ("Detected Bots", "Bots détectés", "检测到的机器人", "検出されたBot", "Bots detectados", "Erkannte Bots"),
    "Canal": ("Channel", "Salon", "频道", "チャンネル", "Canal", "Kanal"),
    "Canal de alertas": ("Alert Channel", "Salon d'alertes", "警报频道", "アラートチャンネル", "Canal de alertas", "Warnkanal"),
    "Canal de logs": ("Log Channel", "Salon de logs", "日志频道", "ログチャンネル", "Canal de logs", "Log-Kanal"),
    "Canales": ("Channels", "Salons", "频道", "チャンネル", "Canais", "Kanäle"),
    "Castigo global": ("Global Punishment", "Sanction globale", "全局惩罚", "全体処罰", "Punição global", "Globale Strafe"),
    "Categoría": ("Category", "Catégorie", "分类", "カテゴリ", "Categoria", "Kategorie"),
    "Color": ("Color", "Couleur", "颜色", "カラー", "Cor", "Farbe"),
    "Color de acento": ("Accent Color", "Couleur d'accent", "强调色", "アクセントカラー", "Cor de destaque", "Akzentfarbe"),
    "Conectado a": ("Connected to", "Connecté à", "已连接至", "接続先", "Conectado a", "Verbunden mit"),
    "Creado": ("Created", "Créé", "创建于", "作成日時", "Criado", "Erstellt"),
    "Creados": ("Created", "Créés", "已创建", "作成数", "Criados", "Erstellt"),
    "Desconectado de": ("Disconnected from", "Déconnecté de", "已断开自", "切断元", "Desconectado de", "Getrennt von"),
    "Detección": ("Detection", "Détection", "检测", "検出", "Detecção", "Erkennung"),
    "Duración": ("Duration", "Durée", "时长", "期間", "Duração", "Dauer"),
    "Edad minima": ("Min Age", "Âge minimum", "最低天数", "最小日数", "Idade mínima", "Mindestalter"),
    "Eliminados": ("Deleted", "Supprimés", "已删除", "削除数", "Excluídos", "Gelöscht"),
    "Enfriamiento": ("Cooldown", "Temps de recharge", "冷却时间", "クールダウン", "Recarga", "Abklingzeit"),
    "Entrada": ("Input", "Entrée", "输入", "入力", "Entrada", "Eingabe"),
    "Estado": ("Status", "État", "状态", "ステータス", "Estado", "Status"),
    "Filtro de usuario": ("User Filter", "Filtre utilisateur", "用户筛选", "ユーザーフィルター", "Filtro de usuário", "Benutzerfilter"),
    "Finaliza": ("Ends", "Se termine", "结束于", "終了", "Termina", "Endet"),
    "Historial borrado": ("Deleted History", "Historique supprimé", "已删除消息", "削除履歴", "Histórico apagado", "Gelöschter Verlauf"),
    "Impacto": ("Impact", "Impact", "影响", "影響", "Impacto", "Auswirkung"),
    "Instrucción": ("Instruction", "Instruction", "指令", "指示", "Instrução", "Anweisung"),
    "Logs": ("Logs", "Logs", "日志", "ログ", "Logs", "Logs"),
    "Longitud": ("Length", "Longueur", "长度", "長さ", "Comprimento", "Länge"),
    "Mantenimiento": ("Maintenance", "Maintenance", "维护模式", "メンテナンス", "Manutenção", "Wartung"),
    "Mass Join": ("Mass Join", "Arrivées massives", "批量加入", "大量参加", "Entrada em Massa", "Massenbeitritt"),
    "Mencionable": ("Mentionable", "Mentionnable", "可提及", "メンション可能", "Mencionável", "Erwähnbar"),
    "Mensaje": ("Message", "Message", "消息", "メッセージ", "Mensagem", "Nachricht"),
    "Mensajes": ("Messages", "Messages", "消息", "メッセージ", "Mensagens", "Nachrichten"),
    "Mensajes revisados": ("Reviewed Messages", "Messages analysés", "已检查消息", "確認済みメッセージ", "Mensagens revisadas", "Geprüfte Nachrichten"),
    "Miembro": ("Member", "Membre", "成员", "メンバー", "Membro", "Mitglied"),
    "Miembros": ("Members", "Membres", "成员", "メンバー", "Membros", "Mitglieder"),
    "Mitigación": ("Mitigation", "Atténuation", "缓解措施", "緩和策", "Mitigação", "Eindämmung"),
    "Moderación": ("Moderation", "Modération", "管理", "モデレーション", "Moderação", "Moderation"),
    "Moderador": ("Moderator", "Modérateur", "版主", "モデレーター", "Moderador", "Moderator"),
    "Modo": ("Mode", "Mode", "模式", "モード", "Modo", "Modus"),
    "Modo ataque": ("Attack Mode", "Mode attaque", "攻击模式", "攻撃モード", "Modo ataque", "Angriffsmodus"),
    "Modo lento": ("Slowmode", "Mode lent", "慢速模式", "低速モード", "Modo lento", "Slowmode"),
    "Modo raid": ("Raid Mode", "Mode raid", "袭击模式", "レイドモード", "Modo raid", "Raid-Modus"),
    "Mostrar separado": ("Hoisted", "Afficher séparément", "单独显示", "メンバーを分けて表示", "Exibir separado", "Getrennt anzeigen"),
    "Motivo": ("Reason", "Motif", "原因", "理由", "Motivo", "Grund"),
    "Motor": ("Engine", "Moteur", "引擎", "エンジン", "Motor", "Engine"),
    "Movido": ("Moved", "Déplacé", "已移动", "移動", "Movido", "Verschoben"),
    "Nivel de riesgo": ("Risk Level", "Niveau de risque", "风险等级", "リスクレベル", "Nível de risco", "Risikostufe"),
    "Nombre": ("Name", "Nom", "名称", "名前", "Nome", "Name"),
    "Omitidos": ("Skipped", "Ignorés", "已跳过", "スキップ", "Ignorados", "Übersprungen"),
    "Penalizacion": ("Penalty", "Sanction", "处罚", "処罰", "Penalidade", "Strafe"),
    "Perfil": ("Profile", "Profil", "配置档", "プロファイル", "Perfil", "Profil"),
    "Periodo": ("Time span", "Période", "时间范围", "期間", "Período", "Zeitraum"),
    "Permisos añadidos": ("Added Permissions", "Permissions ajoutées", "新增权限", "追加された権限", "Permissões adicionadas", "Hinzugefügte Rechte"),
    "Permisos quitados": ("Removed Permissions", "Permissions retirées", "移除权限", "削除された権限", "Permissões removidas", "Entfernte Rechte"),
    "Próximo bump": ("Next Bump", "Prochain bump", "下次顶帖", "次回Bump", "Próximo bump", "Nächster Bump"),
    "Recomendación": ("Recommendation", "Recommandation", "建议", "推奨", "Recomendação", "Empfehlung"),
    "Recordatorio": ("Reminder", "Rappel", "提醒", "リマインダー", "Lembrete", "Erinnerung"),
    "Restaurados": ("Restored", "Restaurés", "已恢复", "復元数", "Restaurados", "Wiederhergestellt"),
    "Resumen": ("Summary", "Résumé", "摘要", "要約", "Resumo", "Zusammenfassung"),
    "Rol": ("Role", "Rôle", "身份组", "ロール", "Cargo", "Rolle"),
    "Rol alerta": ("Alert Role", "Rôle d'alerte", "警报身份组", "アラートロール", "Cargo de alerta", "Warnrolle"),
    "Rol cuarentena": ("Quarantine Role", "Rôle de quarantaine", "隔离身份组", "隔離ロール", "Cargo de quarentena", "Quarantänerolle"),
    "Roles": ("Roles", "Rôles", "身份组", "ロール", "Cargos", "Rollen"),
    "Roles añadidos": ("Added Roles", "Rôles ajoutés", "新增身份组", "追加されたロール", "Cargos adicionados", "Hinzugefügte Rollen"),
    "Roles quitados": ("Removed Roles", "Rôles retirés", "移除身份组", "削除されたロール", "Cargos removidos", "Entfernte Rollen"),
    "Sensibilidad": ("Sensitivity", "Sensibilité", "灵敏度", "感度", "Sensibilidade", "Empfindlichkeit"),
    "Sin avatar": ("No Avatar", "Sans avatar", "无头像", "アバターなし", "Sem avatar", "Ohne Avatar"),
    "Snapshot": ("Snapshot", "Snapshot", "快照", "スナップショット", "Snapshot", "Snapshot"),
    "Tema": ("Topic", "Sujet", "主题", "トピック", "Tópico", "Thema"),
    "Total acumulado": ("Total Count", "Total cumulé", "累计总数", "累計合計", "Total acumulado", "Gesamtanzahl"),
    "Total de advertencias": ("Total Warnings", "Total d'avertissements", "警告总数", "警告合計", "Total de advertências", "Verwarnungen gesamt"),
    "Usos": ("Uses", "Utilisations", "使用次数", "使用回数", "Usos", "Verwendungen"),
    "Usuario": ("User", "Utilisateur", "用户", "ユーザー", "Usuário", "Benutzer"),
    "Voz": ("Voice", "Vocal", "语音", "ボイス", "Voz", "Sprache"),
    "Ámbito": ("Scope", "Portée", "范围", "範囲", "Escopo", "Bereich"),
    "Último bump": ("Last Bump", "Dernier bump", "上次顶帖", "前回のBump", "Último bump", "Letzter Bump"),
    "Propietario": ("Owner", "Propriétaire", "所有者", "所有者", "Proprietário", "Besitzer"),
    "Idioma": ("Language", "Langue", "语言", "言語", "Idioma", "Sprache"),
    "URL personalizada": ("Vanity URL", "URL personnalisée", "自定义链接", "カスタムURL", "URL personalizada", "Vanity-URL"),
    "Descripción": ("Description", "Description", "简介", "説明", "Descrição", "Beschreibung"),
    "Total": ("Total", "Total", "总数", "合計", "Total", "Gesamt"),
    "Humanos": ("Humans", "Humains", "人类", "人間", "Humanos", "Menschen"),
    "Conectados": ("Online", "En ligne", "在线", "オンライン", "Online", "Online"),
    "Límite máx.": ("Max Limit", "Limite max.", "上限", "上限", "Limite máx.", "Max. Limit"),
    "Emojis": ("Emojis", "Émojis", "表情", "絵文字", "Emojis", "Emojis"),
    "Stickers": ("Stickers", "Autocollants", "贴纸", "スタンプ", "Figurinhas", "Sticker"),
    "Nivel": ("Level", "Niveau", "等级", "レベル", "Nível", "Stufe"),
    "Boosts": ("Boosts", "Boosts", "助力", "ブースト", "Impulsos", "Boosts"),
    "Subida máx.": ("Max Upload", "Envoi max.", "最大上传", "最大アップロード", "Envio máx.", "Max. Upload"),
    "Bitrate máx.": ("Max Bitrate", "Débit max.", "最大码率", "最大ビットレート", "Bitrate máx.", "Max. Bitrate"),
    "Verificación": ("Verification", "Vérification", "验证等级", "認証レベル", "Verificação", "Verifizierung"),
    "Filtro explícito": ("Content Filter", "Filtre explicite", "内容过滤", "コンテンツフィルター", "Filtro explícito", "Inhaltsfilter"),
    "2FA moderación": ("Mod 2FA", "2FA modération", "管理两步验证", "管理2FA", "2FA moderação", "Mod-2FA"),
    "Origen": ("Source", "Source", "来源", "ソース", "Origem", "Quelle"),
    "Total aprox.": ("Approx. Total", "Total env.", "约总人数", "概算合計", "Total aprox.", "Ca. gesamt"),
    "Conectados aprox.": ("Approx. Online", "En ligne env.", "约在线", "概算オンライン", "Online aprox.", "Ca. online"),
    "Fondo de invitación": ("Invite Splash", "Fond d'invitation", "邀请背景", "招待背景", "Fundo de convite", "Einladungshintergrund"),
    "Fondo Discovery": ("Discovery Splash", "Fond Découverte", "发现页背景", "ディスカバリー背景", "Fundo Discovery", "Entdecken-Hintergrund"),
}

# Prefijos de títulos compuestos con separador ` · ` o ` — `.
_TITLE_PREFIXES: dict[str, TransTuple] = {
    "Icono": _EXACT_UI["Icono"],
    "Fondo": _EXACT_UI["Fondo"],
    "Fondo Discovery": _EXACT_UI["Fondo Discovery"],
    "Avatar global": _EXACT_UI["Avatar global"],
    "Avatar del servidor": _EXACT_UI["Avatar del servidor"],
    "Banner global": _EXACT_UI["Banner global"],
    "Banner del servidor": _EXACT_UI["Banner del servidor"],
    "Banner": _EXACT_UI["Banner"],
    "Avatar": _EXACT_UI["Avatar"],
    "Historial de nombres": _EXACT_UI["Historial de nombres"],
    "Historial de avatares": _EXACT_UI["Historial de avatares"],
    "Rol": _EXACT_UI["Rol"],
    "Canal": _EXACT_UI["Canal"],
    "Moderación": _EXACT_UI["Moderación"],
    "Historial de moderación": _EXACT_UI["Historial de moderación"],
    "Ranking de Bumps": _EXACT_UI["Ranking de Bumps"],
    "Estado de /bump": _EXACT_UI["Estado de /bump"],
    "Tags": _EXACT_UI["Tags"],
    "Recordatorio": _EXACT_UI["Recordatorio"],
    "Transcripción": _EXACT_UI["Transcripción"],
    "Traducción": _EXACT_UI["Traducción"],
    "Resumen": _EXACT_UI["Resumen"],
    "Instalación de Seguridad": _EXACT_UI["Instalación de Seguridad"],
    "Estado de Seguridad": _EXACT_UI["Estado de Seguridad"],
    "Auditoría de Seguridad": _EXACT_UI["Auditoría de Seguridad"],
    "Antinuke": _EXACT_UI["Antinuke"],
    "Antiraid": _EXACT_UI["Antiraid"],
    "Whitelist": _EXACT_UI["Whitelist"],
    "Filtro": _EXACT_UI["Filtro"],
    "Filtros de Contenido": _EXACT_UI["Filtros de Contenido"],
    "Auto-Respuestas": _EXACT_UI["Auto-Respuestas"],
    "AutoResponder": _EXACT_UI["AutoResponder"],
    "Autoroles": _EXACT_UI["Autoroles"],
    "Verificación": _EXACT_UI["Verificación"],
    "Permisos Efectivos": _EXACT_UI["Permisos Efectivos"],
    "Skeleton": _EXACT_UI["Skeleton"],
    "Skeleton Rebuild": _EXACT_UI["Skeleton Rebuild"],
    "Snapshots": _EXACT_UI["Snapshots"],
}

# Patrones dinámicos con grupos capturados (ordenados del más específico al más general).
# Cada entrada: (regex compilada, tupla de 6 plantillas Python con \1, \2, ...).
_REGEX_PATTERNS: tuple[tuple[re.Pattern[str], TransTuple], ...] = (
    # info_snipe.py
    (
        re.compile(r"^Roles \((\d+)\)$"),
        (r"Roles (\1)", r"Rôles (\1)", r"身份组 (\1)", r"ロール (\1)", r"Cargos (\1)", r"Rollen (\1)"),
    ),
    (
        re.compile(r"^Texto: \*\*(\d+)\*\* · Voz: \*\*(\d+)\*\*$"),
        (
            r"Text: **\1** · Voice: **\2**",
            r"Texte : **\1** · Vocal : **\2**",
            r"文字：**\1** · 语音：**\2**",
            r"テキスト: **\1** · ボイス: **\2**",
            r"Texto: **\1** · Voz: **\2**",
            r"Text: **\1** · Sprache: **\2**",
        ),
    ),
    (
        re.compile(r"^Categorías: \*\*(\d+)\*\* · Foros: \*\*(\d+)\*\*$"),
        (
            r"Categories: **\1** · Forums: **\2**",
            r"Catégories : **\1** · Forums : **\2**",
            r"分类：**\1** · 论坛：**\2**",
            r"カテゴリ: **\1** · フォーラム: **\2**",
            r"Categorias: **\1** · Fóruns: **\2**",
            r"Kategorien: **\1** · Foren: **\2**",
        ),
    ),
    (
        re.compile(r"^Escenarios: \*\*(\d+)\*\* · Hilos activos: \*\*(\d+)\*\*$"),
        (
            r"Stages: **\1** · Active Threads: **\2**",
            r"Conférences : **\1** · Fils actifs : **\2**",
            r"舞台：**\1** · 活跃子区：**\2**",
            r"ステージ: **\1** · アクティブスレッド: **\2**",
            r"Palcos: **\1** · Tópicos ativos: **\2**",
            r"Podium: **\1** · Aktive Threads: **\2**",
        ),
    ),
    (
        re.compile(r"^\*\*Emojis:\*\* \*\*([0-9/]+)\*\* \((\d+) estáticos · (\d+) animados\)$"),
        (
            r"**Emojis:** **\1** (\2 static · \3 animated)",
            r"**Émojis :** **\1** (\2 statiques · \3 animés)",
            r"**表情：** **\1**（\2 静态 · \3 动态）",
            r"**絵文字:** **\1** (静止 \2 · アニメ \3)",
            r"**Emojis:** **\1** (\2 estáticos · \3 animados)",
            r"**Emojis:** **\1** (\2 statisch · \3 animiert)",
        ),
    ),
    (
        re.compile(r"^\*\*Origen:\*\* Vista previa pública \*\(Null no está en este servidor\)\*$"),
        (
            r"**Source:** Public Preview *(Null is not in this server)*",
            r"**Source :** Aperçu public *(Null n'est pas sur ce serveur)*",
            r"**来源：** 公开预览 *（Null 不在此服务器中）*",
            r"**ソース:** 公開プレビュー *(Nullはこのサーバーに参加していません)*",
            r"**Origem:** Prévia pública *(Null não está neste servidor)*",
            r"**Quelle:** Öffentliche Vorschau *(Null ist nicht auf diesem Server)*",
        ),
    ),
    (
        re.compile(r"^\[Icono\]\(([^)]+)\)$"),
        (r"[Icon](\1)", r"[Icône](\1)", r"[图标](\1)", r"[アイコン](\1)", r"[Ícone](\1)", r"[Symbol](\1)"),
    ),
    (
        re.compile(r"^\[Banner\]\(([^)]+)\)$"),
        (r"[Banner](\1)", r"[Bannière](\1)", r"[横幅](\1)", r"[バナー](\1)", r"[Banner](\1)", r"[Banner](\1)"),
    ),
    (
        re.compile(r"^\[Fondo \(Splash\)\]\(([^)]+)\)$"),
        (
            r"[Splash](\1)",
            r"[Arrière-plan (Splash)](\1)",
            r"[邀请背景](\1)",
            r"[招待背景](\1)",
            r"[Fundo (Splash)](\1)",
            r"[Hintergrund (Splash)](\1)",
        ),
    ),
    (
        re.compile(r"^\[Fondo Discovery\]\(([^)]+)\)$"),
        (
            r"[Discovery Splash](\1)",
            r"[Fond Découverte](\1)",
            r"[发现页背景](\1)",
            r"[ディスカバリー背景](\1)",
            r"[Fundo Discovery](\1)",
            r"[Entdecken-Hintergrund](\1)",
        ),
    ),
    (
        re.compile(r"^No se encontró ningún usuario de Discord con el ID (.+)\.$"),
        (
            r"No Discord user was found with ID \1.",
            r"Aucun utilisateur Discord trouvé avec l'ID \1.",
            r"未找到 ID 为 \1 的 Discord 用户。",
            r"ID \1 のDiscordユーザーは見つかりませんでした。",
            r"Nenhum usuário do Discord foi encontrado com o ID \1.",
            r"Kein Discord-Benutzer mit der ID \1 gefunden.",
        ),
    ),
    (
        re.compile(r"^No se pudo consultar el usuario (.+) en Discord en este momento\.$"),
        (
            r"Could not look up user \1 on Discord right now.",
            r"Impossible de consulter l'utilisateur \1 sur Discord pour le moment.",
            r"目前无法在 Discord 上查询用户 \1。",
            r"現在Discordでユーザー \1 を照会できませんでした。",
            r"Não foi possível consultar o usuário \1 no Discord no momento.",
            r"Benutzer \1 konnte derzeit nicht auf Discord abgefragt werden.",
        ),
    ),
    (
        re.compile(
            r"^Null no está en el servidor (.+) y no tiene una vista previa pública "
            r"\(solo los servidores descubribles de Discord permiten vista previa\)\.$"
        ),
        (
            r"Null is not in server \1 and it has no public preview (only discoverable Discord servers allow previews).",
            r"Null n'est pas sur le serveur \1 et aucun aperçu public n'est disponible (seuls les serveurs découvrables en disposent).",
            r"Null 不在服务器 \1 中，且该服务器没有公开预览（仅可发现的 Discord 服务器支持预览）。",
            r"Nullはサーバー \1 に参加しておらず、公開プレビューもありません（発見可能なサーバーのみ対応）。",
            r"Null não está no servidor \1 e ele não tem prévia pública (apenas servidores descobríveis permitem prévia).",
            r"Null ist nicht auf Server \1 und es gibt keine öffentliche Vorschau (nur entdeckbare Server bieten eine Vorschau).",
        ),
    ),
    (
        re.compile(r"^No se pudo consultar el servidor (.+) desde Discord en este momento\.$"),
        (
            r"Could not look up server \1 from Discord right now.",
            r"Impossible de consulter le serveur \1 sur Discord pour le moment.",
            r"目前无法从 Discord 查询服务器 \1。",
            r"現在Discordからサーバー \1 を照会できませんでした。",
            r"Não foi possível consultar o servidor \1 no Discord no momento.",
            r"Server \1 konnte derzeit nicht über Discord abgefragt werden.",
        ),
    ),
    (
        re.compile(r"^Null no está en el servidor (.+) y no se pudo obtener una vista previa pública\.$"),
        (
            r"Null is not in server \1 and a public preview could not be fetched.",
            r"Null n'est pas sur le serveur \1 et aucun aperçu public n'a pu être récupéré.",
            r"Null 不在服务器 \1 中，且无法获取公开预览。",
            r"Nullはサーバー \1 に参加しておらず、公開プレビューを取得できませんでした。",
            r"Null não está no servidor \1 e não foi possível obter uma prévia pública.",
            r"Null ist nicht auf Server \1 und es konnte keine öffentliche Vorschau abgerufen werden.",
        ),
    ),
    (
        re.compile(r"^Null no está en el servidor (.+) y no tiene una vista previa pública disponible\.$"),
        (
            r"Null is not in server \1 and no public preview is available.",
            r"Null n'est pas sur le serveur \1 et aucun aperçu public n'est disponible.",
            r"Null 不在服务器 \1 中，且没有可用的公开预览。",
            r"Nullはサーバー \1 に参加しておらず、利用可能な公開プレビューがありません。",
            r"Null não está no servidor \1 e não há prévia pública disponível.",
            r"Null ist nicht auf Server \1 und es ist keine öffentliche Vorschau verfügbar.",
        ),
    ),
    (
        re.compile(r"^No tienes permisos suficientes para usar este comando\. Permisos requeridos: (.+)\.$"),
        (
            r"You do not have enough permissions to use this command. Required permissions: \1.",
            r"Tu n'as pas assez de permissions pour cette commande. Permissions requises : \1.",
            r"你没有足够的权限使用此命令。所需权限：\1。",
            r"このコマンドを使用する十分な権限がありません。必要な権限: \1。",
            r"Você não tem permissões suficientes para usar este comando. Permissões necessárias: \1.",
            r"Dir fehlen Berechtigungen für diesen Befehl. Erforderliche Berechtigungen: \1.",
        ),
    ),
    (
        re.compile(r"^No tengo permisos suficientes para ejecutar este comando\. Permisos faltantes: (.+)\.$"),
        (
            r"I do not have enough permissions to run this command. Missing permissions: \1.",
            r"Je n'ai pas assez de permissions pour exécuter cette commande. Permissions manquantes : \1.",
            r"我没有足够的权限执行此命令。缺少权限：\1。",
            r"このコマンドを実行する十分な権限がありません。不足している権限: \1。",
            r"Não tenho permissões suficientes para executar este comando. Permissões ausentes: \1.",
            r"Mir fehlen Berechtigungen für diesen Befehl. Fehlende Berechtigungen: \1.",
        ),
    ),
    (
        re.compile(r"^Página (\d+)/(\d+) · (\d+) registro\(s\) · ID: (.+)$"),
        (
            r"Page \1/\2 · \3 record(s) · ID: \4",
            r"Page \1/\2 · \3 entrée(s) · ID : \4",
            r"第 \1/\2 页 · \3 条记录 · ID: \4",
            r"ページ \1/\2 · \3 件 · ID: \4",
            r"Página \1/\2 · \3 registro(s) · ID: \4",
            r"Seite \1/\2 · \3 Einträge · ID: \4",
        ),
    ),
    (
        re.compile(r"^Avatar (\d+) de (\d+) · ID: (.+)$"),
        (
            r"Avatar \1 of \2 · ID: \3",
            r"Avatar \1 sur \2 · ID : \3",
            r"头像 \1/\2 · ID: \3",
            r"アバター \1/\2 · ID: \3",
            r"Avatar \1 de \2 · ID: \3",
            r"Avatar \1 von \2 · ID: \3",
        ),
    ),
    (
        re.compile(r"^(Snipe|EditSnipe) (\d+)/(\d+) · ID autor: (.+)$"),
        (
            r"\1 \2/\3 · Author ID: \4",
            r"\1 \2/\3 · ID auteur : \4",
            r"\1 \2/\3 · 作者 ID: \4",
            r"\1 \2/\3 · 投稿者ID: \4",
            r"\1 \2/\3 · ID do autor: \4",
            r"\1 \2/\3 · Autor-ID: \4",
        ),
    ),
    (
        re.compile(r"^Enviado (.+) · Eliminado (.+)$"),
        (
            r"Sent \1 · Deleted \2",
            r"Envoyé \1 · Supprimé \2",
            r"发送于 \1 · 删除于 \2",
            r"送信 \1 · 削除 \2",
            r"Enviado \1 · Excluído \2",
            r"Gesendet \1 · Gelöscht \2",
        ),
    ),
    (
        re.compile(r"^Enviado (.+) · Editado (.+)$"),
        (
            r"Sent \1 · Edited \2",
            r"Envoyé \1 · Modifié \2",
            r"发送于 \1 · 编辑于 \2",
            r"送信 \1 · 編集 \2",
            r"Enviado \1 · Editado \2",
            r"Gesendet \1 · Bearbeitet \2",
        ),
    ),
    (
        re.compile(r"^Nivel (\d+) · (\d+) boosts$"),
        (
            r"Level \1 · \2 boosts",
            r"Niveau \1 · \2 boosts",
            r"等级 \1 · \2 次助力",
            r"レベル \1 · \2 ブースト",
            r"Nível \1 · \2 impulsos",
            r"Stufe \1 · \2 Boosts",
        ),
    ),
    (
        re.compile(r"^(\d+) texto · (\d+) voz · (\d+) categorías$"),
        (
            r"\1 text · \2 voice · \3 categories",
            r"\1 texte · \2 vocal · \3 catégories",
            r"\1 文字 · \2 语音 · \3 分类",
            r"テキスト \1 · ボイス \2 · カテゴリ \3",
            r"\1 texto · \2 voz · \3 categorias",
            r"\1 Text · \2 Sprache · \3 Kategorien",
        ),
    ),
    (
        re.compile(r"^(\d+) roles · (\d+) emojis$"),
        (
            r"\1 roles · \2 emojis",
            r"\1 rôles · \2 émojis",
            r"\1 个身份组 · \2 个表情",
            r"\1 ロール · \2 絵文字",
            r"\1 cargos · \2 emojis",
            r"\1 Rollen · \2 Emojis",
        ),
    ),
    (
        re.compile(r"^Solo hay \*\*(\d+)\*\* mensaje\(s\) eliminado\(s\) guardado\(s\) en este canal\.$"),
        (
            r"There are only **\1** saved deleted message(s) in this channel.",
            r"Il n'y a que **\1** message(s) supprimé(s) enregistré(s) dans ce salon.",
            r"此频道仅保存了 **\1** 条已删除消息。",
            r"このチャンネルに保存されている削除メッセージは **\1** 件のみです。",
            r"Há apenas **\1** mensagem(ns) excluída(s) salva(s) neste canal.",
            r"Es gibt nur **\1** gespeicherte gelöschte Nachricht(en) in diesem Kanal.",
        ),
    ),
    (
        re.compile(r"^Solo hay \*\*(\d+)\*\* mensaje\(s\) editado\(s\) guardado\(s\) en este canal\.$"),
        (
            r"There are only **\1** saved edited message(s) in this channel.",
            r"Il n'y a que **\1** message(s) modifié(s) enregistré(s) dans ce salon.",
            r"此频道仅保存了 **\1** 条已编辑消息。",
            r"このチャンネルに保存されている編集メッセージは **\1** 件のみです。",
            r"Há apenas **\1** mensagem(ns) editada(s) salva(s) neste canal.",
            r"Es gibt nur **\1** gespeicherte bearbeitete Nachricht(en) in diesem Kanal.",
        ),
    ),
    # mod_audit.py
    (
        re.compile(r"^Caso #(\d+) · Warn #(\d+)$"),
        (r"Case #\1 · Warn #\2", r"Cas #\1 · Avert. #\2", r"案例 #\1 · 警告 #\2", r"ケース #\1 · 警告 #\2", r"Caso #\1 · Aviso #\2", r"Fall #\1 · Warnung #\2"),
    ),
    (
        re.compile(r"^Caso #(\d+)$"),
        (r"Case #\1", r"Cas #\1", r"案例 #\1", r"ケース #\1", r"Caso #\1", r"Fall #\1"),
    ),
    (
        re.compile(r"^Advertencia #(\d+)$"),
        (r"Warning #\1", r"Avertissement #\1", r"警告 #\1", r"警告 #\1", r"Advertência #\1", r"Verwarnung #\1"),
    ),
    (
        re.compile(r"^Mostrando (\d+) caso\(s\)$"),
        (r"Showing \1 case(s)", r"Affichage de \1 cas", r"显示 \1 条记录", r"\1 件を表示中", r"Mostrando \1 caso(s)", r"\1 Fall/Fälle angezeigt"),
    ),
    (
        re.compile(r"^(Mensaje|Servidor|Canal|Rol|Usuario) ID: (.+)$"),
        (r"\1 ID: \2", r"ID \1 : \2", r"\1 ID: \2", r"\1 ID: \2", r"ID (\1): \2", r"\1-ID: \2"),
    ),
    (
        re.compile(r"^Motor: (.+) · Canal #(.+)$"),
        (
            r"Engine: \1 · Channel #\2",
            r"Moteur : \1 · Salon #\2",
            r"引擎: \1 · 频道 #\2",
            r"エンジン: \1 · チャンネル #\2",
            r"Motor: \1 · Canal #\2",
            r"Engine: \1 · Kanal #\2",
        ),
    ),
    (
        re.compile(r"^Has sido baneado de (.+)$"),
        (
            r"You have been banned from \1",
            r"Tu as été banni de \1",
            r"你已被 \1 封禁",
            r"\1 からBANされました",
            r"Você foi banido de \1",
            r"Du wurdest von \1 gebannt",
        ),
    ),
    (
        re.compile(r"^Has sido expulsado de (.+)$"),
        (
            r"You have been kicked from \1",
            r"Tu as été expulsé de \1",
            r"你已被踢出 \1",
            r"\1 からキックされました",
            r"Você foi expulso de \1",
            r"Du wurdest von \1 gekickt",
        ),
    ),
    (
        re.compile(r"^Has recibido una advertencia en (.+)$"),
        (
            r"You received a warning in \1",
            r"Tu as reçu un avertissement sur \1",
            r"你在 \1 收到了一条警告",
            r"\1 で警告を受けました",
            r"Você recebeu uma advertência em \1",
            r"Du hast eine Verwarnung auf \1 erhalten",
        ),
    ),
    (
        re.compile(r"^Advertencias de (.+) \((\d+)\)$"),
        (
            r"Warnings for \1 (\2)",
            r"Avertissements de \1 (\2)",
            r"\1 的警告 (\2)",
            r"\1 の警告 (\2)",
            r"Advertências de \1 (\2)",
            r"Verwarnungen von \1 (\2)",
        ),
    ),
    (
        re.compile(r"^Advertencias de (.+)$"),
        (
            r"Warnings for \1",
            r"Avertissements de \1",
            r"\1 的警告",
            r"\1 の警告",
            r"Advertências de \1",
            r"Verwarnungen von \1",
        ),
    ),
    (
        re.compile(r"^(.+) no tiene advertencias registradas en este servidor\.$"),
        (
            r"\1 has no recorded warnings in this server.",
            r"\1 n'a aucun avertissement enregistré sur ce serveur.",
            r"\1 在此服务器没有警告记录。",
            r"\1 にはこのサーバーでの警告履歴がありません。",
            r"\1 não tem advertências registradas neste servidor.",
            r"\1 hat keine erfassten Verwarnungen auf diesem Server.",
        ),
    ),
    (
        re.compile(r"^El usuario (.+) no figura en la lista de baneos\.$"),
        (
            r"User \1 is not on the ban list.",
            r"L'utilisateur \1 ne figure pas dans la liste des bannissements.",
            r"用户 \1 不在封禁列表中。",
            r"ユーザー \1 はBANリストに存在しません。",
            r"O usuário \1 não está na lista de banimentos.",
            r"Benutzer \1 steht nicht auf der Bannliste.",
        ),
    ),
    (
        re.compile(r"^No se pudo banear al usuario: (.+)$"),
        (r"Could not ban user: \1", r"Impossible de bannir l'utilisateur : \1", r"无法封禁该用户：\1", r"ユーザーをBANできませんでした: \1", r"Não foi possível banir o usuário: \1", r"Benutzer konnte nicht gebannt werden: \1"),
    ),
    (
        re.compile(r"^No se pudo expulsar al usuario: (.+)$"),
        (r"Could not kick user: \1", r"Impossible d'expulser l'utilisateur : \1", r"无法踢出该用户：\1", r"ユーザーをキックできませんでした: \1", r"Não foi possível expulsar o usuário: \1", r"Benutzer konnte nicht gekickt werden: \1"),
    ),
    (
        re.compile(r"^No se pudo aislar al usuario: (.+)$"),
        (r"Could not time out user: \1", r"Impossible d'exclure l'utilisateur : \1", r"无法禁言该用户：\1", r"ユーザーをタイムアウトできませんでした: \1", r"Não foi possível silenciar o usuário: \1", r"Benutzer konnte nicht in Timeout versetzt werden: \1"),
    ),
    (
        re.compile(r"^No se pudo completar el desbaneo: (.+)$"),
        (r"Could not complete unban: \1", r"Impossible de terminer le débannissement : \1", r"无法完成解封：\1", r"BAN解除を完了できませんでした: \1", r"Não foi possível concluir o desbanimento: \1", r"Entbannen fehlgeschlagen: \1"),
    ),
    (
        re.compile(r"^No se pudo retirar el aislamiento: (.+)$"),
        (r"Could not remove timeout: \1", r"Impossible de lever l'exclusion : \1", r"无法解除禁言：\1", r"タイムアウトを解除できませんでした: \1", r"Não foi possível remover o silenciamento: \1", r"Timeout konnte nicht aufgehoben werden: \1"),
    ),
    (
        re.compile(r"^Error al borrar mensajes: (.+)$"),
        (r"Error deleting messages: \1", r"Erreur lors de la suppression des messages : \1", r"删除消息出错：\1", r"メッセージ削除エラー: \1", r"Erro ao apagar mensagens: \1", r"Fehler beim Löschen von Nachrichten: \1"),
    ),
    (
        re.compile(r"^No se pudo ajustar el modo lento: (.+)$"),
        (r"Could not update slowmode: \1", r"Impossible de régler le mode lent : \1", r"无法设置慢速模式：\1", r"低速モードを変更できませんでした: \1", r"Não foi possível ajustar o modo lento: \1", r"Slowmode konnte nicht angepasst werden: \1"),
    ),
    (
        re.compile(r"^No se pudo bloquear el canal: (.+)$"),
        (r"Could not lock channel: \1", r"Impossible de verrouiller le salon : \1", r"无法锁定频道：\1", r"チャンネルをロックできませんでした: \1", r"Não foi possível bloquear o canal: \1", r"Kanal konnte nicht gesperrt werden: \1"),
    ),
    (
        re.compile(r"^No se pudo desbloquear el canal: (.+)$"),
        (r"Could not unlock channel: \1", r"Impossible de déverrouiller le salon : \1", r"无法解锁频道：\1", r"チャンネルのロック解除に失敗しました: \1", r"Não foi possível desbloquear o canal: \1", r"Kanal konnte nicht entsperrt werden: \1"),
    ),
    (
        re.compile(r"^Error leyendo mensajes del canal: (.+)$"),
        (r"Error reading channel messages: \1", r"Erreur lors de la lecture des messages : \1", r"读取频道消息出错：\1", r"チャンネルメッセージの読み取りエラー: \1", r"Erro ao ler mensagens do canal: \1", r"Fehler beim Lesen der Kanalnachrichten: \1"),
    ),
    # community.py
    (
        re.compile(r"^Recordatorio #(\d+)$"),
        (r"Reminder #\1", r"Rappel #\1", r"提醒 #\1", r"リマインダー #\1", r"Lembrete #\1", r"Erinnerung #\1"),
    ),
    (
        re.compile(r"^(\d+)/(\d+) activos$"),
        (r"\1/\2 active", r"\1/\2 actifs", r"\1/\2 活跃", r"\1/\2 有効", r"\1/\2 ativos", r"\1/\2 aktiv"),
    ),
    (
        re.compile(r"^El enfriamiento de \*\*(.+?) min\*\* ha terminado\. Ya puedes usar (.+?)\.(.*)$"),
        (
            r"The **\1 min** cooldown has ended. You can now use \2.\3",
            r"Le délai de **\1 min** est terminé. Tu peux à nouveau utiliser \2.\3",
            r"**\1 分钟**冷却已结束，现在可以使用 \2。\3",
            r"**\1分**のクールダウンが終了しました。\2 を使用できます。\3",
            r"O tempo de recarga de **\1 min** terminou. Já pode usar \2.\3",
            r"Die Abklingzeit von **\1 Min.** ist vorbei. Du kannst \2 wieder nutzen.\3",
        ),
    ),
    (
        re.compile(r"^Tag (.+) guardado en ámbito \*\*(.+)\*\*\.$"),
        (
            r"Tag \1 saved in **\2** scope.",
            r"Tag \1 enregistré dans la portée **\2**.",
            r"标签 \1 已保存到 **\2** 范围。",
            r"タグ \1 を **\2** 範囲に保存しました。",
            r"Tag \1 salva no escopo **\2**.",
            r"Tag \1 im Bereich **\2** gespeichert.",
        ),
    ),
    (
        re.compile(r"^Úsalo con (.+)\.$"),
        (r"Use it with \1.", r"Utilise-le avec \1.", r"使用 \1 调用。", r"\1 で使用できます。", r"Use com \1.", r"Nutze es mit \1."),
    ),
    (
        re.compile(r"^Te avisaré (.+) \((.+)\)\.$"),
        (
            r"I'll remind you \1 (\2).",
            r"Je te préviendrai \1 (\2).",
            r"我将在 \1（\2）提醒你。",
            r"\1（\2）にお知らせします。",
            r"Vou avisar você \1 (\2).",
            r"Ich erinnere dich \1 (\2).",
        ),
    ),
    (
        re.compile(r"^Ahora estás AFK \((.+)\)\.$"),
        (
            r"You are now AFK (\1).",
            r"Tu es maintenant AFK (\1).",
            r"你现在处于 AFK 状态（\1）。",
            r"AFK状態になりました（\1）。",
            r"Você está AFK agora (\1).",
            r"Du bist jetzt AFK (\1).",
        ),
    ),
    (
        re.compile(r"^Bienvenido/a de vuelta, \*\*(.+)\*\*\. Estuviste AFK \*\*(.+)\*\*\.$"),
        (
            r"Welcome back, **\1**. You were AFK for **\2**.",
            r"Bon retour, **\1**. Tu as été AFK pendant **\2**.",
            r"欢迎回来，**\1**。你离开了 **\2**。",
            r"おかえりなさい、**\1** さん。**\2** 間AFKでした。",
            r"Bem-vindo(a) de volta, **\1**. Você ficou AFK por **\2**.",
            r"Willkommen zurück, **\1**. Du warst **\2** AFK.",
        ),
    ),
    (
        re.compile(r"^\*\*(.+)\*\* está AFK \((.+)\): (.+)$"),
        (
            r"**\1** is AFK (\2): \3",
            r"**\1** est AFK (\2) : \3",
            r"**\1** 正在 AFK（\2）：\3",
            r"**\1** さんはAFK中です（\2）: \3",
            r"**\1** está AFK (\2): \3",
            r"**\1** ist AFK (\2): \3",
        ),
    ),
    (
        re.compile(r"^Bumps reiniciados \(\*\*(.+)\*\*\): \*\*(\d+)\*\* registro\(s\) eliminados\.$"),
        (
            r"Bumps reset (**\1**): **\2** record(s) deleted.",
            r"Bumps réinitialisés (**\1**) : **\2** entrée(s) supprimée(s).",
            r"顶帖统计已重置（**\1**）：删除了 **\2** 条记录。",
            r"Bump統計をリセットしました（**\1**）: **\2** 件削除。",
            r"Bumps reiniciados (**\1**): **\2** registro(s) removidos.",
            r"Bumps zurückgesetzt (**\1**): **\2** Einträge gelöscht.",
        ),
    ),
    (
        re.compile(r"^Tag (.+) \(\*\*(.+)\*\*\) actualizado\.$"),
        (r"Tag \1 (**\2**) updated.", r"Tag \1 (**\2**) mis à jour.", r"标签 \1（**\2**）已更新。", r"タグ \1（**\2**）を更新しました。", r"Tag \1 (**\2**) atualizada.", r"Tag \1 (**\2**) aktualisiert."),
    ),
    (
        re.compile(r"^Tag (.+) \(\*\*(.+)\*\*\) eliminado\.$"),
        (r"Tag \1 (**\2**) deleted.", r"Tag \1 (**\2**) supprimé.", r"标签 \1（**\2**）已删除。", r"タグ \1（**\2**）を削除しました。", r"Tag \1 (**\2**) excluída.", r"Tag \1 (**\2**) gelöscht."),
    ),
    (
        re.compile(r"^No encontré el tag (.+) en ámbito \*\*(.+)\*\*\.$"),
        (r"Tag \1 not found in **\2** scope.", r"Tag \1 introuvable dans la portée **\2**.", r"在 **\2** 范围内未找到标签 \1。", r"**\2** 範囲にタグ \1 が見つかりません。", r"Tag \1 não encontrada no escopo **\2**.", r"Tag \1 im Bereich **\2** nicht gefunden."),
    ),
    (
        re.compile(r"^No encontré el tag (.+)\.$"),
        (r"Tag \1 not found.", r"Tag \1 introuvable.", r"未找到标签 \1。", r"タグ \1 が見つかりません。", r"Tag \1 não encontrada.", r"Tag \1 nicht gefunden."),
    ),
    (
        re.compile(r"^Ya existe el tag (.+) en ámbito \*\*(.+)\*\*\.$"),
        (r"Tag \1 already exists in **\2** scope.", r"Le tag \1 existe déjà dans la portée **\2**.", r"标签 \1 在 **\2** 范围内已存在。", r"タグ \1 は **\2** 範囲にすでに存在します。", r"A tag \1 já existe no escopo **\2**.", r"Tag \1 existiert bereits im Bereich **\2**."),
    ),
    (
        re.compile(r"^Recordatorio (.+) cancelado\.$"),
        (r"Reminder \1 canceled.", r"Rappel \1 annulé.", r"提醒 \1 已取消。", r"リマインダー \1 をキャンセルしました。", r"Lembrete \1 cancelado.", r"Erinnerung \1 abgebrochen."),
    ),
    (
        re.compile(r"^El contenido es demasiado largo \(máximo \*\*(.+?)\*\* caracteres\)\.$"),
        (
            r"Content is too long (max **\1** characters).",
            r"Le contenu est trop long (maximum **\1** caractères).",
            r"内容过长（最多 **\1** 个字符）。",
            r"内容が長すぎます（最大 **\1** 文字）。",
            r"O conteúdo é muito longo (máximo **\1** caracteres).",
            r"Der Inhalt ist zu lang (max. **\1** Zeichen).",
        ),
    ),
    (
        re.compile(r"^El contenido debe tener entre 1 y (.+?) caracteres\.$"),
        (
            r"Content must be between 1 and \1 characters.",
            r"Le contenu doit contenir entre 1 et \1 caractères.",
            r"内容长度必须在 1 到 \1 个字符之间。",
            r"内容は1〜\1文字である必要があります。",
            r"O conteúdo deve ter entre 1 e \1 caracteres.",
            r"Der Inhalt muss zwischen 1 und \1 Zeichen lang sein.",
        ),
    ),
    (
        re.compile(r"^Tag bloqueado por moderación IA \((.+)\): (.+)$"),
        (r"Tag blocked by AI moderation (\1): \2", r"Tag bloqué par la modération IA (\1) : \2", r"标签被 AI 审核拦截（\1）：\2", r"AIモデレーションによりタグがブロックされました（\1）: \2", r"Tag bloqueada pela moderação IA (\1): \2", r"Tag durch KI-Moderation blockiert (\1): \2"),
    ),
    (
        re.compile(r"^Edición bloqueada por moderación IA \((.+)\): (.+)$"),
        (r"Edit blocked by AI moderation (\1): \2", r"Modification bloquée par la modération IA (\1) : \2", r"编辑被 AI 审核拦截（\1）：\2", r"AIモデレーションにより編集がブロックされました（\1）: \2", r"Edição bloqueada pela moderação IA (\1): \2", r"Bearbeitung durch KI-Moderation blockiert (\1): \2"),
    ),
    # steal.py
    (
        re.compile(r"^\*\*(.+)\*\* se importó al servidor \((.+)\)\.$"),
        (
            r"**\1** was imported to the server (\2).",
            r"**\1** a été importé sur le serveur (\2).",
            r"**\1** 已导入服务器（\2）。",
            r"**\1** をサーバーにインポートしました（\2）。",
            r"**\1** foi importado para o servidor (\2).",
            r"**\1** wurde auf den Server importiert (\2).",
        ),
    ),
    (
        re.compile(r"^(.+) importado correctamente al servidor\.$"),
        (
            r"\1 imported to the server successfully.",
            r"\1 importé sur le serveur avec succès.",
            r"\1 已成功导入服务器。",
            r"\1 をサーバーにインポートしました。",
            r"\1 importado com sucesso para o servidor.",
            r"\1 erfolgreich auf den Server importiert.",
        ),
    ),
    (
        re.compile(r"^Este servidor ya usa \*\*(\d+)/(\d+)\*\* espacios de stickers\.$"),
        (
            r"This server already uses **\1/\2** sticker slots.",
            r"Ce serveur utilise déjà **\1/\2** emplacements d'autocollants.",
            r"此服务器已使用 **\1/\2** 个贴纸槽位。",
            r"このサーバーはすでにスタンプ枠 **\1/\2** を使用しています。",
            r"Este servidor já usa **\1/\2** espaços de figurinhas.",
            r"Dieser Server nutzt bereits **\1/\2** Sticker-Plätze.",
        ),
    ),
    (
        re.compile(r"^No se encontró ningún sticker en los últimos \*\*(\d+)\*\* mensajes de este canal\.$"),
        (
            r"No sticker found in the last **\1** messages of this channel.",
            r"Aucun autocollant trouvé dans les **\1** derniers messages de ce salon.",
            r"此频道最近 **\1** 条消息中未找到贴纸。",
            r"このチャンネルの最新 **\1** 件のメッセージにスタンプはありませんでした。",
            r"Nenhuma figurinha encontrada nas últimas **\1** mensagens deste canal.",
            r"Kein Sticker in den letzten **\1** Nachrichten dieses Kanals gefunden.",
        ),
    ),
    (
        re.compile(r"^No quedan espacios disponibles para emojis (.+) \(\*\*(\d+)/(\d+)\*\*\)\.$"),
        (
            r"No available slots left for \1 emojis (**\2/\3**).",
            r"Aucun emplacement libre pour les émojis \1 (**\2/\3**).",
            r"没有剩余的 \1 表情槽位（**\2/\3**）。",
            r"\1 絵文字の空き枠がありません（**\2/\3**）。",
            r"Não restam espaços disponíveis para emojis \1 (**\2/\3**).",
            r"Keine freien Plätze mehr für \1-Emojis (**\2/\3**).",
        ),
    ),
    (
        re.compile(r"^Progreso: \*\*(\d+)/(\d+)\*\* miembros \((.+)\)\.$"),
        (
            r"Progress: **\1/\2** members (\3).",
            r"Progression : **\1/\2** membres (\3).",
            r"进度：**\1/\2** 名成员（\3）。",
            r"進捗: **\1/\2** メンバー（\3）。",
            r"Progresso: **\1/\2** membros (\3).",
            r"Fortschritt: **\1/\2** Mitglieder (\3).",
        ),
    ),
    (
        re.compile(r"^No se pudo subir el sticker \(HTTP (\d+)\)\.$"),
        (r"Could not upload sticker (HTTP \1).", r"Impossible d'envoyer l'autocollant (HTTP \1).", r"无法上传贴纸（HTTP \1）。", r"スタンプをアップロードできませんでした（HTTP \1）。", r"Não foi possível enviar a figurinha (HTTP \1).", r"Sticker konnte nicht hochgeladen werden (HTTP \1)."),
    ),
    (
        re.compile(r"^No se pudo crear el emoji \(HTTP (\d+)\)\.$"),
        (r"Could not create emoji (HTTP \1).", r"Impossible de créer l'émoji (HTTP \1).", r"无法创建表情（HTTP \1）。", r"絵文字を作成できませんでした（HTTP \1）。", r"Não foi possível criar o emoji (HTTP \1).", r"Emoji konnte nicht erstellt werden (HTTP \1)."),
    ),
    (
        re.compile(r"^No se pudo descargar el (?:recurso|archivo) \(HTTP (\d+)\)\.$"),
        (r"Could not download file (HTTP \1).", r"Impossible de télécharger le fichier (HTTP \1).", r"无法下载文件（HTTP \1）。", r"ファイルをダウンロードできませんでした（HTTP \1）。", r"Não foi possível baixar o arquivo (HTTP \1).", r"Datei konnte nicht heruntergeladen werden (HTTP \1)."),
    ),
    (
        re.compile(r"^URL (?:bloqueada por seguridad|no permitida): (.+)$"),
        (r"URL blocked for security: \1", r"URL bloquée par sécurité : \1", r"URL 因安全原因被拦截：\1", r"セキュリティによりURLがブロックされました: \1", r"URL bloqueada por segurança: \1", r"URL aus Sicherheitsgründen blockiert: \1"),
    ),
    # media_fx.py y ai_tools.py
    (
        re.compile(r"^Formato (.+)\.$"),
        (r"Format \1.", r"Format \1.", r"格式 \1。", r"形式 \1。", r"Formato \1.", r"Format \1."),
    ),
    (
        re.compile(r"^Convertido a (.+)\.$"),
        (r"Converted to \1.", r"Converti en \1.", r"已转换为 \1。", r"\1 に変換しました。", r"Convertido para \1.", r"Konvertiert zu \1."),
    ),
    (
        re.compile(r"^Escala (.+)\.$"),
        (r"Scale \1.", r"Échelle \1.", r"缩放 \1。", r"倍率 \1。", r"Escala \1.", r"Skalierung \1."),
    ),
    (
        re.compile(r"^Intensidad (.+)\.$"),
        (r"Intensity \1.", r"Intensité \1.", r"强度 \1。", r"強度 \1。", r"Intensidade \1.", r"Intensität \1."),
    ),
    (
        re.compile(r"^GIF animado · intensidad (.+)\.$"),
        (r"Animated GIF · intensity \1.", r"GIF animé · intensité \1.", r"动态 GIF · 强度 \1。", r"アニメーションGIF · 強度 \1。", r"GIF animado · intensidade \1.", r"Animiertes GIF · Intensität \1."),
    ),
    (
        re.compile(r"^Fuerza (.+)\.$"),
        (r"Strength \1.", r"Force \1.", r"力度 \1。", r"強さ \1。", r"Força \1.", r"Stärke \1."),
    ),
    (
        re.compile(r"^Velocidad (.+)\.$"),
        (r"Speed \1.", r"Vitesse \1.", r"速度 \1。", r"速度 \1。", r"Velocidade \1.", r"Geschwindigkeit \1."),
    ),
    (
        re.compile(r"^Factor (.+)\.$"),
        (r"Factor \1.", r"Facteur \1.", r"倍率 \1。", r"倍率 \1。", r"Fator \1.", r"Faktor \1."),
    ),
    (
        re.compile(r"^Nivel (.+)\.$"),
        (r"Level \1.", r"Niveau \1.", r"等级 \1。", r"レベル \1。", r"Nível \1.", r"Stufe \1."),
    ),
    (
        re.compile(r"^(.+) · Cuota imágenes: (.+)$"),
        (r"\1 · Image quota: \2", r"\1 · Quota images : \2", r"\1 · 图片额度: \2", r"\1 · 画像クォータ: \2", r"\1 · Cota de imagens: \2", r"\1 · Bildkontingent: \2"),
    ),
    (
        re.compile(r"^(.+) · Voz: (.+) \((.+)\) · (.+) caracteres$"),
        (
            r"\1 · Voice: \2 (\3) · \4 characters",
            r"\1 · Voix : \2 (\3) · \4 caractères",
            r"\1 · 语音: \2 (\3) · \4 字符",
            r"\1 · 音声: \2 (\3) · \4 文字",
            r"\1 · Voz: \2 (\3) · \4 caracteres",
            r"\1 · Stimme: \2 (\3) · \4 Zeichen",
        ),
    ),
    (
        re.compile(r"^El texto tiene (.+?) caracteres y el límite de (.+?) es de (.+?)\.$"),
        (
            r"The text has \1 characters and the limit for \2 is \3.",
            r"Le texte contient \1 caractères et la limite de \2 est de \3.",
            r"文本共 \1 个字符，\2 的上限为 \3。",
            r"テキストは\1文字ですが、\2 の上限は\3文字です。",
            r"O texto tem \1 caracteres e o limite de \2 é \3.",
            r"Der Text hat \1 Zeichen; das Limit für \2 liegt bei \3.",
        ),
    ),
    (
        re.compile(r"^El texto supera el límite de (.+?) caracteres para (.+?)\.$"),
        (
            r"The text exceeds the \1 character limit for \2.",
            r"Le texte dépasse la limite de \1 caractères pour \2.",
            r"文本超出了 \2 的 \1 字符限制。",
            r"テキストが \2 の上限（\1文字）を超えています。",
            r"O texto excede o limite de \1 caracteres para \2.",
            r"Der Text überschreitet das Limit von \1 Zeichen für \2.",
        ),
    ),
    (
        re.compile(r"^El archivo (?:adjunto |remoto )?supera el (?:límite )?máximo(?: de)? \(?(.+?)\)?\.?$"),
        (
            r"The file exceeds the maximum limit of \1.",
            r"Le fichier dépasse la limite maximale de \1.",
            r"文件超出了 \1 的最大限制。",
            r"ファイルが最大上限（\1）を超えています。",
            r"O arquivo excede o limite máximo de \1.",
            r"Die Datei überschreitet das Maximum von \1.",
        ),
    ),
    (
        re.compile(r"^El archivo supera el límite de \*\*(.+?)\*\*\.$"),
        (
            r"The file exceeds the **\1** limit.",
            r"Le fichier dépasse la limite de **\1**.",
            r"文件超出了 **\1** 限制。",
            r"ファイルが **\1** の上限を超えています。",
            r"O arquivo excede o limite de **\1**.",
            r"Die Datei überschreitet das Limit von **\1**.",
        ),
    ),
    (
        re.compile(r"^La imagen adjunta supera el límite máximo \((.+?)\)\.$"),
        (
            r"The attached image exceeds the maximum limit (\1).",
            r"L'image jointe dépasse la limite maximale (\1).",
            r"附件图片超出了最大限制（\1）。",
            r"添付画像が最大上限（\1）を超えています。",
            r"A imagem anexada excede o limite máximo (\1).",
            r"Das angehängte Bild überschreitet das Maximum (\1).",
        ),
    ),
    (
        re.compile(r"^La imagen resultante supera el límite de (.+?) de Discord\.$"),
        (
            r"The resulting image exceeds Discord's \1 limit.",
            r"L'image résultante dépasse la limite de \1 de Discord.",
            r"生成的图片超出了 Discord 的 \1 限制。",
            r"出力画像がDiscordの上限（\1）を超えています。",
            r"A imagem resultante excede o limite de \1 do Discord.",
            r"Das Ergebnisbild überschreitet Discords Limit von \1.",
        ),
    ),
    (
        re.compile(r"^El vídeo dura (.+?) y el límite es de 15 minutos\.$"),
        (
            r"The video is \1 long and the limit is 15 minutes.",
            r"La vidéo dure \1 et la limite est de 15 minutes.",
            r"视频时长为 \1，上限为 15 分钟。",
            r"動画の長さは \1 ですが、上限は15分です。",
            r"O vídeo dura \1 e o limite é de 15 minutos.",
            r"Das Video ist \1 lang; das Limit beträgt 15 Minuten.",
        ),
    ),
    (
        re.compile(r"^El video dura (.+?) s y el máximo para (.+?) es de (.+?) segundos\.$"),
        (
            r"The video is \1 s long and the maximum for \2 is \3 seconds.",
            r"La vidéo dure \1 s et le maximum pour \2 est de \3 secondes.",
            r"视频时长为 \1 秒，\2 最长支持 \3 秒。",
            r"動画は\1秒ですが、\2 の最大は\3秒です。",
            r"O vídeo dura \1 s e o máximo para \2 é \3 segundos.",
            r"Das Video ist \1 s lang; das Maximum für \2 beträgt \3 Sekunden.",
        ),
    ),
    (
        re.compile(r"^No está disponible la herramienta del sistema (.+)\.$"),
        (
            r"System tool \1 is not available.",
            r"L'outil système \1 n'est pas disponible.",
            r"系统工具 \1 不可用。",
            r"システムツール \1 が利用できません。",
            r"A ferramenta de sistema \1 não está disponível.",
            r"Das Systemwerkzeug \1 ist nicht verfügbar.",
        ),
    ),
    (
        re.compile(r"^Error al procesar con (.+)\.$"),
        (r"Processing error with \1.", r"Erreur de traitement avec \1.", r"使用 \1 处理时出错。", r"\1 での処理中にエラーが発生しました。", r"Erro ao processar com \1.", r"Verarbeitungsfehler mit \1."),
    ),
    (
        re.compile(r"^Transcripción completa adjunta en \*\*transcripcion\.txt\*\*\.$"),
        (
            r"Full transcription attached in **transcripcion.txt**.",
            r"Transcription complète jointe dans **transcripcion.txt**.",
            r"完整转录已附在 **transcripcion.txt** 中。",
            r"全文の文字起こしは **transcripcion.txt** に添付されています。",
            r"Transcrição completa anexada em **transcripcion.txt**.",
            r"Vollständige Transkription angehängt in **transcripcion.txt**.",
        ),
    ),
    (
        re.compile(r"^Traducción completa adjunta en \*\*traduccion\.txt\*\*\.$"),
        (
            r"Full translation attached in **traduccion.txt**.",
            r"Traduction complète jointe dans **traduccion.txt**.",
            r"完整翻译已附在 **traduccion.txt** 中。",
            r"全文の翻訳は **traduccion.txt** に添付されています。",
            r"Tradução completa anexada em **traduccion.txt**.",
            r"Vollständige Übersetzung angehängt in **traduccion.txt**.",
        ),
    ),
    # security/*
    (
        re.compile(r"^Whitelist de (.+)$"),
        (r"Whitelist for \1", r"Liste blanche de \1", r"\1 的白名单", r"\1 のホワイトリスト", r"Lista branca de \1", r"Whitelist für \1"),
    ),
    (
        re.compile(r"^Escribe el código: (.+)$"),
        (r"Enter the code: \1", r"Saisis le code : \1", r"输入验证码：\1", r"コードを入力: \1", r"Digite o código: \1", r"Gib den Code ein: \1"),
    ),
    (
        re.compile(r"^(.+) completó la verificación\.$"),
        (
            r"\1 completed verification.",
            r"\1 a terminé la vérification.",
            r"\1 已完成验证。",
            r"\1 が認証を完了しました。",
            r"\1 concluiu a verificação.",
            r"\1 hat die Verifizierung abgeschlossen.",
        ),
    ),
    (
        re.compile(r"^Se detecto actividad no autorizada en \*\*(.+)\*\*\.$"),
        (
            r"Unauthorized activity detected in **\1**.",
            r"Activité non autorisée détectée sur **\1**.",
            r"在 **\1** 检测到未授权活动。",
            r"**\1** で不正なアクティビティを検出しました。",
            r"Atividade não autorizada detectada em **\1**.",
            r"Unbefugte Aktivität auf **\1** erkannt.",
        ),
    ),
    (
        re.compile(r"^Se aplico \*\*(.+)\*\* en \*\*(.+)\*\*\.$"),
        (
            r"Applied **\1** in **\2**.",
            r"**\1** appliqué sur **\2**.",
            r"已在 **\2** 执行 **\1**。",
            r"**\2** で **\1** を適用しました。",
            r"**\1** aplicado em **\2**.",
            r"**\1** auf **\2** angewendet.",
        ),
    ),
    (
        re.compile(r"^Se restauro (.+) \(cambio no autorizado a (.+)\)\.$"),
        (
            r"Restored \1 (unauthorized change to \2).",
            r"\1 restauré (modification non autorisée vers \2).",
            r"已还原 \1（未授权修改为 \2）。",
            r"\1 を復元しました（\2 への不正変更）。",
            r"\1 restaurado (alteração não autorizada para \2).",
            r"\1 wiederhergestellt (unbefugte Änderung zu \2).",
        ),
    ),
    (
        re.compile(r"^Modo mantenimiento \*\*([^*]+)\*\*\.$"),
        (
            r"Maintenance mode **\1**.",
            r"Mode maintenance **\1**.",
            r"维护模式：**\1**。",
            r"メンテナンスモード: **\1**。",
            r"Modo de manutenção **\1**.",
            r"Wartungsmodus **\1**.",
        ),
    ),
    (
        re.compile(r"^\*\*(\d+)\*\* ingresos en (.+?)\. Modo raid activado por (.+?)\.$"),
        (
            r"**\1** joins in \2. Raid mode enabled for \3.",
            r"**\1** arrivées en \2. Mode raid activé pour \3.",
            r"在 \2 内有 **\1** 次加入。袭击模式已启用 \3。",
            r"\2 間に **\1** 件の参加。レイドモードを \3 有効化しました。",
            r"**\1** entradas em \2. Modo raid ativado por \3.",
            r"**\1** Beitritte in \2. Raid-Modus für \3 aktiviert.",
        ),
    ),
    (
        re.compile(r"^Miembros sancionados: \*\*(\d+)\*\* \((.+)\)\.$"),
        (
            r"Members sanctioned: **\1** (\2).",
            r"Membres sanctionnés : **\1** (\2).",
            r"已处罚成员：**\1**（\2）。",
            r"処罰されたメンバー: **\1**（\2）。",
            r"Membros punidos: **\1** (\2).",
            r"Sanktionierte Mitglieder: **\1** (\2).",
        ),
    ),
    (
        re.compile(r"^\*\*(.+)\*\* \((.+)\) no tiene avatar personalizado\.$"),
        (
            r"**\1** (\2) does not have a custom avatar.",
            r"**\1** (\2) n'a pas d'avatar personnalisé.",
            r"**\1**（\2）没有自定义头像。",
            r"**\1**（\2）はカスタムアバターを設定していません。",
            r"**\1** (\2) não possui avatar personalizado.",
            r"**\1** (\2) hat keinen benutzerdefinierten Avatar.",
        ),
    ),
    (
        re.compile(r"^\*\*(.+)\*\* \((.+)\) — creada hace \*\*(\d+)\*\* dias \(minimo requerido: (.+)\)\.$"),
        (
            r"**\1** (\2) — created **\3** days ago (minimum required: \4).",
            r"**\1** (\2) — créé il y a **\3** jours (minimum requis : \4).",
            r"**\1**（\2）— 创建于 **\3** 天前（最低要求：\4）。",
            r"**\1**（\2）— 作成から **\3** 日（最小要件: \4）。",
            r"**\1** (\2) — criada há **\3** dias (mínimo exigido: \4).",
            r"**\1** (\2) — vor **\3** Tagen erstellt (Mindestanforderung: \4).",
        ),
    ),
    (
        re.compile(r"^Motivo: (.+)$"),
        (r"Reason: \1", r"Motif : \1", r"原因：\1", r"理由: \1", r"Motivo: \1", r"Grund: \1"),
    ),
    (
        re.compile(r"^Deteccion: \*\*(.+)\*\*$"),
        (r"Detection: **\1**", r"Détection : **\1**", r"检测：**\1**", r"検出: **\1**", r"Detecção: **\1**", r"Erkennung: **\1**"),
    ),
    (
        re.compile(r"^(Mencionable|Separado|Gestionado): \*\*(Sí|No)\*\*$"),
        (r"\1: **\2**", r"\1 : **\2**", r"\1：**\2**", r"\1: **\2**", r"\1: **\2**", r"\1: **\2**"),
    ),
)

# Descripciones de comandos/grupos/subcomandos slash (cada traducción <= 100 caracteres).
_COMMAND_DESCRIPTIONS: dict[str, TransTuple] = {
    # info_snipe.py
    "Muestra el avatar en alta resolución de un usuario.": (
        "Show a user's high-resolution avatar.",
        "Affiche l'avatar haute résolution d'un utilisateur.",
        "显示用户的高清头像。",
        "ユーザーの高解像度アバターを表示します。",
        "Mostra o avatar em alta resolução de um usuário.",
        "Zeigt den hochauflösenden Avatar eines Benutzers.",
    ),
    "Muestra el banner de perfil o color de acento de un usuario.": (
        "Show a user's profile banner or accent color.",
        "Affiche la bannière de profil ou la couleur d'accent d'un utilisateur.",
        "显示用户的个人资料横幅或强调色。",
        "ユーザーのプロフィールバナーまたはアクセントカラーを表示します。",
        "Mostra o banner de perfil ou a cor de destaque de um usuário.",
        "Zeigt das Profilbanner oder die Akzentfarbe eines Benutzers.",
    ),
    "Muestra información detallada de un usuario.": (
        "Show detailed information about a user.",
        "Affiche les informations détaillées d'un utilisateur.",
        "显示用户的详细信息。",
        "ユーザーの詳細情報を表示します。",
        "Mostra informações detalhadas de um usuário.",
        "Zeigt detaillierte Informationen über einen Benutzer.",
    ),
    "Muestra información general del servidor actual.": (
        "Show general information about the current server.",
        "Affiche les informations générales du serveur actuel.",
        "显示当前服务器的概况信息。",
        "現在のサーバーの一般情報を表示します。",
        "Mostra informações gerais do servidor atual.",
        "Zeigt allgemeine Informationen über den aktuellen Server.",
    ),
    "Muestra información completa del servidor actual o de otro por ID.": (
        "Show full information for this server or another by ID.",
        "Affiche les infos complètes de ce serveur ou d'un autre par ID.",
        "显示当前服务器或指定 ID 服务器的完整信息。",
        "現在または指定IDのサーバーの詳細情報を表示します。",
        "Mostra informações completas deste servidor ou outro por ID.",
        "Zeigt vollständige Infos zu diesem oder einem anderen Server per ID.",
    ),
    "Muestra información y permisos clave de un rol del servidor.": (
        "Show info and key permissions for a server role.",
        "Affiche les infos et permissions clés d'un rôle du serveur.",
        "显示服务器身份组的信息和关键权限。",
        "サーバーロールの情報と主要権限を表示します。",
        "Mostra informações e permissões principais de um cargo.",
        "Zeigt Infos und wichtige Berechtigungen einer Serverrolle.",
    ),
    "Muestra información y permisos sobrescritos de un canal.": (
        "Show info and permission overwrites for a channel.",
        "Affiche les infos et permissions remplacées d'un salon.",
        "显示频道信息和权限覆盖设置。",
        "チャンネル情報と権限の上書き設定を表示します。",
        "Mostra informações e permissões sobrescritas de um canal.",
        "Zeigt Infos und Berechtigungsüberschreibungen eines Kanals.",
    ),
    "Muestra el historial de nombres y apodos registrados de un usuario.": (
        "Show recorded username and nickname history for a user.",
        "Affiche l'historique des noms et pseudos d'un utilisateur.",
        "显示用户记录的名称与昵称历史。",
        "ユーザーの記録された名前・ニックネーム履歴を表示します。",
        "Mostra o histórico de nomes e apelidos de um usuário.",
        "Zeigt den Namens- und Spitznamenverlauf eines Benutzers.",
    ),
    "Explora el historial de avatares registrados de un usuario.": (
        "Browse a user's recorded avatar history.",
        "Parcourt l'historique des avatars enregistrés d'un utilisateur.",
        "浏览用户记录的头像历史。",
        "ユーザーの記録されたアバター履歴を閲覧します。",
        "Explora o histórico de avatares registrados de um usuário.",
        "Durchsucht den erfassten Avatarverlauf eines Benutzers.",
    ),
    "Muestra el último mensaje eliminado en este canal (hasta 15).": (
        "Show the last deleted message in this channel (up to 15).",
        "Affiche le dernier message supprimé dans ce salon (jusqu'à 15).",
        "查看此频道最近删除的消息（最多 15 条）。",
        "このチャンネルで最後に削除されたメッセージを表示します（最大15件）。",
        "Mostra a última mensagem excluída neste canal (até 15).",
        "Zeigt die zuletzt gelöschte Nachricht in diesem Kanal (bis zu 15).",
    ),
    "Muestra el último mensaje editado en este canal (hasta 15).": (
        "Show the last edited message in this channel (up to 15).",
        "Affiche le dernier message modifié dans ce salon (jusqu'à 15).",
        "查看此频道最近编辑的消息（最多 15 条）。",
        "このチャンネルで最後に編集されたメッセージを表示します（最大15件）。",
        "Mostra a última mensagem editada neste canal (até 15).",
        "Zeigt die zuletzt bearbeitete Nachricht in diesem Kanal (bis zu 15).",
    ),
    # mod_audit.py
    "Moderación del servidor, moderación IA y auditoría": (
        "Server moderation, AI moderation, and audit logging",
        "Modération du serveur, modération IA et journal d'audit",
        "服务器管理、AI 自动审核与审计日志",
        "サーバー管理・AIモデレーション・監査ログ",
        "Moderação do servidor, moderação IA e auditoria",
        "Servermoderation, KI-Moderation und Audit-Log",
    ),
    "Banea a un miembro del servidor.": (
        "Ban a member from the server.",
        "Bannit un membre du serveur.",
        "封禁服务器中的一名成员。",
        "サーバーからメンバーをBANします。",
        "Bane um membro do servidor.",
        "Bannt ein Mitglied vom Server.",
    ),
    "Revoca el baneo de un usuario por su ID.": (
        "Unban a user by their ID.",
        "Débannit un utilisateur via son ID.",
        "通过用户 ID 解除封禁。",
        "ユーザーIDを指定してBANを解除します。",
        "Remove o banimento de um usuário pelo ID.",
        "Entbannt einen Benutzer anhand seiner ID.",
    ),
    "Expulsa a un miembro del servidor.": (
        "Kick a member from the server.",
        "Expulse un membre du serveur.",
        "将一名成员踢出服务器。",
        "サーバーからメンバーをキックします。",
        "Expulsa um membro do servidor.",
        "Kickt ein Mitglied vom Server.",
    ),
    "Aísla temporalmente a un miembro (máx. 28 días).": (
        "Temporarily time out a member (max 28 days).",
        "Exclut temporairement un membre (max 28 jours).",
        "临时禁言一名成员（最长 28 天）。",
        "メンバーを一時タイムアウトします（最大28日）。",
        "Silencia temporariamente um membro (máx. 28 dias).",
        "Versetzt ein Mitglied vorübergehend ins Timeout (max. 28 Tage).",
    ),
    "Retira el aislamiento activo de un miembro.": (
        "Remove an active timeout from a member.",
        "Lève l'exclusion temporaire active d'un membre.",
        "解除成员当前的禁言状态。",
        "メンバーのタイムアウトを解除します。",
        "Remove o silenciamento ativo de um membro.",
        "Hebt ein aktives Timeout eines Mitglieds auf.",
    ),
    "Registra una advertencia formal a un miembro.": (
        "Record a formal warning for a member.",
        "Enregistre un avertissement formel pour un membre.",
        "向成员发出正式警告。",
        "メンバーに正式な警告を記録します。",
        "Registra uma advertência formal para um membro.",
        "Erfasst eine formelle Verwarnung für ein Mitglied.",
    ),
    "Lista las advertencias activas de un miembro.": (
        "List active warnings for a member.",
        "Liste les avertissements actifs d'un membre.",
        "列出成员当前的警告记录。",
        "メンバーの有効な警告一覧を表示します。",
        "Lista as advertências ativas de um membro.",
        "Listet aktive Verwarnungen eines Mitglieds auf.",
    ),
    "Limpia todas las advertencias de un miembro.": (
        "Clear all warnings for a member.",
        "Efface tous les avertissements d'un membre.",
        "清空成员的所有警告记录。",
        "メンバーのすべての警告をクリアします。",
        "Limpa todas as advertências de um membro.",
        "Löscht alle Verwarnungen eines Mitglieds.",
    ),
    "Borra mensajes en lote en el canal actual (1-100).": (
        "Bulk delete messages in the current channel (1-100).",
        "Supprime des messages en masse dans ce salon (1-100).",
        "批量删除当前频道的消息（1-100 条）。",
        "現在のチャンネルでメッセージを一括削除します（1〜100件）。",
        "Apaga mensagens em lote no canal atual (1-100).",
        "Löscht Nachrichten im aktuellen Kanal in Massen (1–100).",
    ),
    "Configura el modo lento de un canal (0-21600s).": (
        "Configure slowmode for a channel (0-21600s).",
        "Configure le mode lent d'un salon (0-21600s).",
        "设置频道慢速模式（0-21600 秒）。",
        "チャンネルの低速モードを設定します（0〜21600秒）。",
        "Configura o modo lento de um canal (0-21600s).",
        "Konfiguriert den Slowmode eines Kanals (0–21600s).",
    ),
    "Bloquea el envío de mensajes de @everyone en un canal.": (
        "Lock @everyone from sending messages in a channel.",
        "Verrouille l'envoi de messages pour @everyone dans un salon.",
        "锁定频道，禁止 @everyone 发送消息。",
        "チャンネルで@everyoneのメッセージ送信をロックします。",
        "Bloqueia o envio de mensagens de @everyone em um canal.",
        "Sperrt Nachrichten von @everyone in einem Kanal.",
    ),
    "Desbloquea el envío de mensajes de @everyone en un canal.": (
        "Unlock @everyone to send messages in a channel.",
        "Déverrouille l'envoi de messages pour @everyone dans un salon.",
        "解锁频道，允许 @everyone 发送消息。",
        "チャンネルで@everyoneのメッセージ送信ロックを解除します。",
        "Desbloqueia o envio de mensagens de @everyone em um canal.",
        "Entsperrt Nachrichten von @everyone in einem Kanal.",
    ),
    "Muestra los últimos 15 casos de moderación del servidor.": (
        "Show the last 15 moderation cases in this server.",
        "Affiche les 15 derniers cas de modération du serveur.",
        "显示服务器最近 15 条管理记录。",
        "サーバーの最新15件のモデレーション履歴を表示します。",
        "Mostra os últimos 15 casos de moderação do servidor.",
        "Zeigt die letzten 15 Moderationsfälle des Servers.",
    ),
    "Analiza con IA los mensajes recientes del canal.": (
        "Analyze recent channel messages with AI.",
        "Analyse les messages récents du salon avec l'IA.",
        "使用 AI 分析频道近期消息。",
        "AIでチャンネルの最新メッセージを分析します。",
        "Analisa com IA as mensagens recentes do canal.",
        "Analysiert aktuelle Kanalnachrichten mit KI.",
    ),
    "Configura el sistema de AutoMod IA del servidor.": (
        "Configure the server's AI AutoMod system.",
        "Configure le système d'AutoMod IA du serveur.",
        "配置服务器的 AI 自动审核系统。",
        "サーバーのAI AutoModシステムを設定します。",
        "Configura o sistema de AutoMod IA do servidor.",
        "Konfiguriert das KI-AutoMod-System des Servers.",
    ),
    "Configura el registro avanzado de auditoría del servidor.": (
        "Configure the server's advanced audit log.",
        "Configure le journal d'audit avancé du serveur.",
        "配置服务器的高级审计日志。",
        "サーバーの高度な監査ログを設定します。",
        "Configura o registro avançado de auditoria do servidor.",
        "Konfiguriert das erweiterte Audit-Log des Servers.",
    ),
    # community.py
    "Seguimiento, ranking y recordatorios de bumps del servidor.": (
        "Server bump tracking, leaderboard, and reminders.",
        "Suivi, classement et rappels de bumps du serveur.",
        "服务器顶帖追踪、排行榜与提醒。",
        "サーバーのBump追跡・ランキング・リマインダー。",
        "Rastreamento, ranking e lembretes de bumps do servidor.",
        "Server-Bump-Tracking, Rangliste und Erinnerungen.",
    ),
    "Configura la detección y recordatorio de bumps (solo admins).": (
        "Configure bump detection and reminders (admins only).",
        "Configure la détection et les rappels de bumps (admins).",
        "配置顶帖检测与提醒（仅管理员）。",
        "Bump検出とリマインダーを設定します（管理者のみ）。",
        "Configura a detecção e lembretes de bumps (admins).",
        "Konfiguriert Bump-Erkennung und Erinnerungen (nur Admins).",
    ),
    "Muestra el ranking de bumps de este servidor.": (
        "Show this server's bump leaderboard.",
        "Affiche le classement des bumps de ce serveur.",
        "显示此服务器的顶帖排行榜。",
        "このサーバーのBumpランキングを表示します。",
        "Mostra o ranking de bumps deste servidor.",
        "Zeigt die Bump-Rangliste dieses Servers.",
    ),
    "Muestra la configuración y último bump del servidor.": (
        "Show bump settings and last bump in this server.",
        "Affiche la configuration et le dernier bump du serveur.",
        "显示服务器的顶帖设置与上次顶帖记录。",
        "サーバーのBump設定と最後のBumpを表示します。",
        "Mostra a configuração e o último bump do servidor.",
        "Zeigt Bump-Einstellungen und den letzten Bump des Servers.",
    ),
    "Reinicia las estadísticas de bumps del servidor (admins).": (
        "Reset server bump statistics (admins).",
        "Réinitialise les statistiques de bumps du serveur (admins).",
        "重置服务器顶帖统计（管理员）。",
        "サーバーのBump統計をリセットします（管理者）。",
        "Reinicia as estatísticas de bumps do servidor (admins).",
        "Setzt die Bump-Statistiken des Servers zurück (Admins).",
    ),
    "Abre el popup para configurar el ranking de bumps en vivo cada 2 min (admins).": (
        "Open setup popup for live 2-min bump leaderboard (admins).",
        "Ouvre le popup du classement de bumps en direct (2 min, admins).",
        "打开弹窗配置每 2 分钟自动更新的顶帖排行榜（管理员）。",
        "2分毎更新のBumpランキング設定ポップアップを開きます（管理者）。",
        "Abre popup do ranking de bumps ao vivo a cada 2 min (admins).",
        "Öffnet Setup für Live-Bump-Ranking alle 2 Min. (Admins).",
    ),
    "Abre el panel interactivo con vista previa, textos, estilo y roles de bumps.": (
        "Open interactive panel for bump leaderboard style, texts & roles.",
        "Ouvre le panneau interactif (aperçu, style, textes, rôles bumps).",
        "打开交互式顶帖排行榜面板（预览、样式、文本与身份组）。",
        "Bumpランキングのプレビュー・装飾・ロール設定パネルを開きます。",
        "Abre painel interativo com prévia, estilo, textos e cargos de bumps.",
        "Öffnet interaktives Panel für Bump-Ranking-Design & Rollen.",
    ),
    "Configura roles de recompensa para Top 1, Top 2 y Top 3 en bumps (admins).": (
        "Configure Top 1, Top 2, and Top 3 bump reward roles (admins).",
        "Configure les rôles de récompense Top 1/2/3 en bumps (admins).",
        "配置顶帖前 1/2/3 名的自动身份组奖励（管理员）。",
        "Bump上位1〜3位の報酬ロールを設定します（管理者）。",
        "Configura cargos de recompensa para Top 1, 2 e 3 em bumps (admins).",
        "Konfiguriert Belohnungsrollen für Top 1/2/3 bei Bumps (Admins).",
    ),
    "Tags rápidos de servidor y globales moderados con IA.": (
        "AI-moderated server and global quick tags.",
        "Tags rapides de serveur et globaux modérés par IA.",
        "由 AI 审核的服务器与全局快捷标签。",
        "AIモデレーション対応のサーバー＆グローバルタグ。",
        "Tags rápidas de servidor e globais moderadas por IA.",
        "KI-moderierte Server- und globale Schnell-Tags.",
    ),
    "Muestra el contenido de un tag (prioriza servidor sobre global).": (
        "Show a tag's content (prefers server over global).",
        "Affiche le contenu d'un tag (priorité serveur sur global).",
        "显示标签内容（优先显示服务器标签）。",
        "タグの内容を表示します（サーバータグ優先）。",
        "Mostra o conteúdo de uma tag (prioriza servidor sobre global).",
        "Zeigt den Inhalt eines Tags (Server vor Global).",
    ),
    "Crea un nuevo tag de servidor o global (moderado por IA).": (
        "Create a new server or global tag (AI-moderated).",
        "Crée un nouveau tag de serveur ou global (modéré par IA).",
        "创建新的服务器或全局标签（经 AI 审核）。",
        "新しいサーバーまたはグローバルタグを作成します（AI審査）。",
        "Cria uma nova tag de servidor ou global (moderada por IA).",
        "Erstellt einen neuen Server- oder globalen Tag (KI-moderiert).",
    ),
    "Edita un tag existente (autor o admin; pasa moderación IA).": (
        "Edit an existing tag (author or admin; AI-moderated).",
        "Modifie un tag existant (auteur ou admin ; modéré par IA).",
        "编辑已有标签（作者或管理员；经 AI 审核）。",
        "既存タグを編集します（作成者または管理者・AI審査）。",
        "Edita uma tag existente (autor ou admin; moderação IA).",
        "Bearbeitet einen Tag (Autor oder Admin; KI-moderiert).",
    ),
    "Elimina un tag (autor o administrador).": (
        "Delete a tag (author or administrator).",
        "Supprime un tag (auteur ou administrateur).",
        "删除标签（作者或管理员）。",
        "タグを削除します（作成者または管理者）。",
        "Exclui uma tag (autor ou administrador).",
        "Löscht einen Tag (Autor oder Administrator).",
    ),
    "Muestra el texto sin formato de un tag para copiarlo.": (
        "Show raw text of a tag for easy copying.",
        "Affiche le texte brut d'un tag pour le copier.",
        "显示标签的纯文本以便复制。",
        "コピー用にタグの生のテキストを表示します。",
        "Mostra o texto sem formatação de uma tag para copiar.",
        "Zeigt den Rohtext eines Tags zum Kopieren.",
    ),
    "Lista los tags disponibles con sus usos.": (
        "List available tags and their usage counts.",
        "Liste les tags disponibles avec leur nombre d'utilisations.",
        "列出可用标签及其使用次数。",
        "利用可能なタグと使用回数を一覧表示します。",
        "Lista as tags disponíveis com seus usos.",
        "Listet verfügbare Tags samt Nutzungsanzahl auf.",
    ),
    "Muestra información detallada de un tag.": (
        "Show detailed information about a tag.",
        "Affiche les informations détaillées d'un tag.",
        "显示标签的详细信息。",
        "タグの詳細情報を表示します。",
        "Mostra informações detalhadas de uma tag.",
        "Zeigt detaillierte Informationen über einen Tag.",
    ),
    "Herramientas de moderación de tags (solo administradores).": (
        "Tag moderation tools (administrators only).",
        "Outils de modération des tags (administrateurs uniquement).",
        "标签管理工具（仅限管理员）。",
        "タグ管理ツール（管理者のみ）。",
        "Ferramentas de moderação de tags (apenas administradores).",
        "Tag-Moderationswerkzeuge (nur Administratoren).",
    ),
    "Recordatorios personales y avisos automáticos de enfriamiento de comandos.": (
        "Personal reminders and automatic command cooldown alerts.",
        "Rappels personnels et alertes automatiques de recharge.",
        "个人提醒与命令冷却自动通知。",
        "個人リマインダーとコマンドクールダウン自動通知。",
        "Lembretes pessoais e avisos automáticos de recarga.",
        "Persönliche Erinnerungen und Abklingzeit-Benachrichtigungen.",
    ),
    "Programa un recordatorio personal.": (
        "Schedule a personal reminder.",
        "Programme un rappel personnel.",
        "设置一条个人提醒。",
        "個人リマインダーを予約します。",
        "Agenda um lembrete pessoal.",
        "Plant eine persönliche Erinnerung.",
    ),
    "Te avisa cuando vuelva a estar disponible un comando o cuota.": (
        "Notify you when a command or quota becomes available again.",
        "Te prévient quand une commande ou un quota redevient disponible.",
        "当命令或额度恢复可用时通知你。",
        "コマンドやクォータが再び利用可能になった際に通知します。",
        "Avisa quando um comando ou cota voltar a ficar disponível.",
        "Benachrichtigt dich, sobald Befehl oder Kontingent wieder frei ist.",
    ),
    "Lista tus recordatorios activos.": (
        "List your active reminders.",
        "Liste tes rappels actifs.",
        "列出你当前的提醒。",
        "有効なリマインダーを一覧表示します。",
        "Lista seus lembretes ativos.",
        "Listet deine aktiven Erinnerungen auf.",
    ),
    "Cancela uno de tus recordatorios activos.": (
        "Cancel one of your active reminders.",
        "Annule l'un de tes rappels actifs.",
        "取消一条活跃的提醒。",
        "有効なリマインダーを1件キャンセルします。",
        "Cancela um dos seus lembretes ativos.",
        "Bricht eine deiner aktiven Erinnerungen ab.",
    ),
    "Activa tu estado AFK con un motivo opcional.": (
        "Enable your AFK status with an optional reason.",
        "Active ton statut AFK avec un motif facultatif.",
        "开启 AFK 离开状态（可附原因）。",
        "任意の理由付きでAFK状態を有効にします。",
        "Ativa seu status AFK com um motivo opcional.",
        "Aktiviert deinen AFK-Status mit optionalem Grund.",
    ),
    # steal.py
    "Importa emojis, stickers o imágenes como emoji al servidor.": (
        "Import emojis, stickers, or images as emojis to the server.",
        "Importe des émojis, autocollants ou images en émoji sur le serveur.",
        "将表情、贴纸或图片导入为服务器表情。",
        "絵文字・スタンプ・画像をサーバーにインポートします。",
        "Importa emojis, figurinhas ou imagens como emoji no servidor.",
        "Importiert Emojis, Sticker oder Bilder als Emoji auf den Server.",
    ),
    "Importa uno o varios emojis personalizados (hasta 15) o una URL CDN al servidor.": (
        "Import up to 15 custom emojis or a CDN URL to the server.",
        "Importe jusqu'à 15 émojis personnalisés ou une URL CDN.",
        "导入最多 15 个自定义表情或 CDN 链接到服务器。",
        "最大15個のカスタム絵文字またはCDN URLをサーバーに追加します。",
        "Importa até 15 emojis personalizados ou uma URL CDN ao servidor.",
        "Importiert bis zu 15 benutzerdefinierte Emojis oder eine CDN-URL.",
    ),
    "Importa un sticker de un mensaje del canal o del historial reciente al servidor.": (
        "Import a sticker from a message or recent channel history.",
        "Importe un autocollant d'un message ou de l'historique récent.",
        "从频道消息或近期记录中导入贴纸到服务器。",
        "メッセージや最近の履歴からスタンプをサーバーに追加します。",
        "Importa uma figurinha de uma mensagem ou histórico recente.",
        "Importiert einen Sticker aus einer Nachricht oder dem Verlauf.",
    ),
    "Convierte cualquier imagen o GIF (adjunto, URL o reciente) en un emoji del servidor.": (
        "Turn any image or GIF (file, URL, or recent) into a server emoji.",
        "Convertit toute image ou GIF en émoji du serveur.",
        "将任意图片或 GIF 转换为服务器表情。",
        "画像やGIF（添付・URL・最新）をサーバー絵文字に変換します。",
        "Converte qualquer imagem ou GIF em um emoji do servidor.",
        "Wandelt jedes Bild oder GIF in ein Server-Emoji um.",
    ),
    "Asigna o retira un rol de forma masiva a humanos, bots o todos los miembros.": (
        "Bulk add or remove a role for humans, bots, or all members.",
        "Ajoute ou retire un rôle en masse aux humains, bots ou tous.",
        "批量为人类、机器人或全体成员添加或移除身份组。",
        "人間・Bot・全メンバーにロールを一括付与または剥奪します。",
        "Adiciona ou remove um cargo em massa para humanos, bots ou todos.",
        "Fügt eine Rolle massenhaft hinzu oder entfernt sie für Menschen/Bots/alle.",
    ),
    # media_fx.py
    "Descarga video, audio MP3 o GIF desde una URL pública.": (
        "Download video, MP3 audio, or GIF from a public URL.",
        "Télécharge une vidéo, un audio MP3 ou un GIF depuis une URL.",
        "从公开链接下载视频、MP3 音频或 GIF。",
        "公開URLから動画・MP3音声・GIFをダウンロードします。",
        "Baixa vídeo, áudio MP3 ou GIF de uma URL pública.",
        "Lädt Video, MP3-Audio oder GIF von einer öffentlichen URL.",
    ),
    "Añade una barra blanca superior con texto sobre una imagen o GIF.": (
        "Add a white top caption bar with text to an image or GIF.",
        "Ajoute une barre blanche supérieure avec texte sur une image ou GIF.",
        "为图片或 GIF 添加顶部白色文字标题栏。",
        "画像やGIFの上部に白いキャプションバーを追加します。",
        "Adiciona uma barra branca superior com texto em uma imagem ou GIF.",
        "Fügt eine weiße Textleiste oben auf ein Bild oder GIF hinzu.",
    ),
    "Convierte imágenes, GIFs, videos o audios a otro formato.": (
        "Convert images, GIFs, videos, or audio to another format.",
        "Convertit images, GIFs, vidéos ou audios dans un autre format.",
        "将图片、GIF、视频或音频转换为其他格式。",
        "画像・GIF・動画・音声を別形式に変換します。",
        "Converte imagens, GIFs, vídeos ou áudios para outro formato.",
        "Konvertiert Bilder, GIFs, Videos oder Audios in ein anderes Format.",
    ),
    "Redimensiona una imagen, GIF o video (16 a 2048 px).": (
        "Resize an image, GIF, or video (16 to 2048 px).",
        "Redimensionne une image, un GIF ou une vidéo (16 à 2048 px).",
        "调整图片、GIF 或视频尺寸（16 至 2048 px）。",
        "画像・GIF・動画をリサイズします（16〜2048 px）。",
        "Redimensiona uma imagem, GIF ou vídeo (16 a 2048 px).",
        "Ändert die Größe von Bild, GIF oder Video (16–2048 px).",
    ),
    "Amplía una imagen, GIF o emoji personalizado de Discord.": (
        "Enlarge an image, GIF, or custom Discord emoji.",
        "Agrandit une image, un GIF ou un émoji Discord personnalisé.",
        "放大图片、GIF 或 Discord 自定义表情。",
        "画像・GIF・Discordカスタム絵文字を拡大します。",
        "Amplia uma imagem, GIF ou emoji personalizado do Discord.",
        "Vergrößert ein Bild, GIF oder benutzerdefiniertes Discord-Emoji.",
    ),
    "Comprime una imagen, GIF o video (medio, alto o extremo).": (
        "Compress an image, GIF, or video (medium, high, or extreme).",
        "Compresse une image, un GIF ou une vidéo (moyen, fort, extrême).",
        "压缩图片、GIF 或视频（中等、高度或极限）。",
        "画像・GIF・動画を圧縮します（中・高・極限）。",
        "Comprime uma imagem, GIF ou vídeo (médio, alto ou extremo).",
        "Komprimiert Bild, GIF oder Video (mittel, hoch oder extrem).",
    ),
    "Añade texto clásico estilo Impact arriba y abajo de una imagen o GIF.": (
        "Add classic Impact-style top and bottom meme text to an image/GIF.",
        "Ajoute un texte mème Impact en haut et en bas d'une image ou GIF.",
        "在图片或 GIF 上下添加经典 Impact 风格梗图文字。",
        "画像やGIFの上下にクラシックなImpact風ミーム文字を追加します。",
        "Adiciona texto clássico estilo Impact no topo e base da imagem/GIF.",
        "Fügt klassischen Impact-Meme-Text oben und unten hinzu.",
    ),
    "Aplica distorsión liquid-rescale a una imagen o GIF.": (
        "Apply liquid-rescale distortion to an image or GIF.",
        "Applique une distorsion liquid-rescale à une image ou un GIF.",
        "对图片或 GIF 应用液态缩放扭曲效果。",
        "画像やGIFにリキッドリスケール歪みを適用します。",
        "Aplica distorção liquid-rescale a uma imagem ou GIF.",
        "Wendet Liquid-Rescale-Verzerrung auf Bild oder GIF an.",
    ),
    "Genera un GIF animado de distorsión liquid-rescale.": (
        "Generate an animated liquid-rescale distortion GIF.",
        "Génère un GIF animé de distorsion liquid-rescale.",
        "生成液态缩放扭曲动画 GIF。",
        "リキッドリスケール歪みのアニメーションGIFを生成します。",
        "Gera um GIF animado com distorção liquid-rescale.",
        "Erzeugt ein animiertes Liquid-Rescale-Verzerrungs-GIF.",
    ),
    "Contrae una imagen o GIF hacia el centro.": (
        "Implode an image or GIF toward the center.",
        "Contracte une image ou un GIF vers le centre.",
        "将图片或 GIF 向中心收缩。",
        "画像やGIFを中心へ収縮させます。",
        "Contrai uma imagem ou GIF em direção ao centro.",
        "Zieht ein Bild oder GIF zur Mitte zusammen.",
    ),
    "Expande una imagen o GIF desde el centro.": (
        "Explode an image or GIF outward from the center.",
        "Dilate une image ou un GIF depuis le centre.",
        "将图片或 GIF 从中心向外膨胀。",
        "画像やGIFを中心から外へ膨張させます。",
        "Expande uma imagem ou GIF a partir do centro.",
        "Dehnt ein Bild oder GIF von der Mitte nach außen aus.",
    ),
    "Convierte una imagen o GIF en un GIF giratorio en bucle.": (
        "Turn an image or GIF into a looping spinning GIF.",
        "Convertit une image ou un GIF en GIF tournant en boucle.",
        "将图片或 GIF 制作成循环旋转 GIF。",
        "画像やGIFをループ回転するGIFに変換します。",
        "Transforma uma imagem ou GIF em um GIF giratório em loop.",
        "Wandelt Bild oder GIF in ein sich drehendes Loop-GIF um.",
    ),
    "Aplica filtro deepfry extremo a una imagen o GIF.": (
        "Apply an extreme deepfry filter to an image or GIF.",
        "Applique un filtre deepfry extrême à une image ou un GIF.",
        "对图片或 GIF 应用极限油炸（Deepfry）滤镜。",
        "画像やGIFに極端なディープフライ加工を適用します。",
        "Aplica filtro deepfry extremo a uma imagem ou GIF.",
        "Wendet einen extremen Deepfry-Filter auf Bild oder GIF an.",
    ),
    "Invierte la reproducción de un GIF animado, video o audio.": (
        "Reverse playback of an animated GIF, video, or audio.",
        "Inverse la lecture d'un GIF animé, d'une vidéo ou d'un audio.",
        "倒放动态 GIF、视频或音频。",
        "アニメーションGIF・動画・音声を逆再生します。",
        "Inverte a reprodução de um GIF animado, vídeo ou áudio.",
        "Kehrt die Wiedergabe von animiertem GIF, Video oder Audio um.",
    ),
    "Cambia la velocidad de un GIF animado, video o audio.": (
        "Change playback speed of an animated GIF, video, or audio.",
        "Change la vitesse d'un GIF animé, d'une vidéo ou d'un audio.",
        "更改动态 GIF、视频或音频的播放速度。",
        "アニメーションGIF・動画・音声の再生速度を変更します。",
        "Altera a velocidade de um GIF animado, vídeo ou áudio.",
        "Ändert die Geschwindigkeit von GIF, Video oder Audio.",
    ),
    "Aplica efecto Nightcore (velocidad y tono +25%) a audio o video.": (
        "Apply Nightcore effect (+25% speed & pitch) to audio or video.",
        "Applique l'effet Nightcore (vitesse et tonalité +25%) à l'audio/vidéo.",
        "为音频或视频应用 Nightcore 效果（速度与音调 +25%）。",
        "音声・動画にNightcore効果（速度・ピッチ+25%）を適用します。",
        "Aplica efeito Nightcore (velocidade e tom +25%) em áudio/vídeo.",
        "Wendet Nightcore-Effekt (+25% Tempo & Tonhöhe) auf Audio/Video an.",
    ),
    "Aplica efecto Slowed + Reverb a un audio o video.": (
        "Apply Slowed + Reverb effect to audio or video.",
        "Applique l'effet Slowed + Reverb à un audio ou une vidéo.",
        "为音频或视频应用慢速加混响（Slowed + Reverb）效果。",
        "音声・動画にSlowed + Reverb効果を適用します。",
        "Aplica efeito Slowed + Reverb a um áudio ou vídeo.",
        "Wendet Slowed + Reverb auf Audio oder Video an.",
    ),
    "Potencia los graves de un audio o video.": (
        "Boost the bass of an audio or video file.",
        "Renforce les basses d'un audio ou d'une vidéo.",
        "增强音频或视频的低音效果。",
        "音声または動画の低音をブーストします。",
        "Potencializa os graves de um áudio ou vídeo.",
        "Verstärkt den Bass einer Audio- oder Videodatei.",
    ),
    # ai_tools.py & help_ui.py
    "Genera una imagen con IA (FLUX-3 gratis, Gemini Image o Nano Banana 3).": (
        "Generate an AI image (free FLUX-3, Gemini Image, or Nano Banana 3).",
        "Génère une image IA (FLUX-3 gratuit, Gemini Image ou Nano Banana 3).",
        "使用 AI 生成图片（免费 FLUX-3、Gemini Image 或 Nano Banana 3）。",
        "AI画像を生成します（無料 FLUX-3・Gemini Image・Nano Banana 3）。",
        "Gera uma imagem com IA (FLUX-3 grátis, Gemini Image ou Nano Banana 3).",
        "Erzeugt ein KI-Bild (kostenloses FLUX-3, Gemini Image oder Nano Banana 3).",
    ),
    "Edita o fusiona 1 o 2 fotos reales con Gemini Image / Nano Banana 3.": (
        "Edit or merge 1–2 real photos with Gemini Image / Nano Banana 3.",
        "Modifie ou fusionne 1–2 photos avec Gemini Image / Nano Banana 3.",
        "使用 Gemini Image / Nano Banana 3 编辑或融合 1–2 张照片。",
        "Gemini Image / Nano Banana 3で1〜2枚の写真を編集・合成します。",
        "Edita ou mescla 1–2 fotos com Gemini Image / Nano Banana 3.",
        "Bearbeitet oder kombiniert 1–2 Fotos mit Gemini Image / Nano Banana 3.",
    ),
    "Genera un vídeo con IA desde texto o imágenes (respeta ratio y multi-referencia).": (
        "Generate an AI video from text or images (keeps aspect ratio & multi-reference).",
        "Génère une vidéo IA depuis texte ou images (ratio préservé et multi-références).",
        "从文本或图片生成 AI 视频（保持比例并支持多图参考）。",
        "テキストや画像からAI動画を生成します（比率維持・複数参照対応）。",
        "Gera um vídeo com IA a partir de texto ou imagens (mantém ratio e multi-referência).",
        "Erzeugt ein KI-Video aus Text oder Bildern (behält Verhältnis & Multi-Referenz).",
    ),
    "[PREMIUM] Reemplaza 1 o 2 personas en un vídeo de referencia usando sus fotos.": (
        "[PREMIUM] Replace 1 or 2 people in a reference video using their photos.",
        "[PREMIUM] Remplace 1 ou 2 personnes dans une vidéo de référence avec leurs photos.",
        "[PREMIUM] 使用照片替换参考视频中的 1 或 2 名人物。",
        "[PREMIUM] 写真を使って参照動画内の1〜2人の人物を差し替えます。",
        "[PREMIUM] Substitui 1 ou 2 pessoas em um vídeo de referência usando fotos.",
        "[PREMIUM] Ersetzt 1 oder 2 Personen in einem Referenzvideo mit ihren Fotos.",
    ),
    "Anima una imagen en un GIF corto (hasta 3 s) preservando su relación de aspecto.": (
        "Animate an image into a short GIF (up to 3 s) preserving its aspect ratio.",
        "Anime une image en GIF court (jusqu'à 3 s) en préservant son ratio.",
        "将图片动画化为短 GIF（最长 3 秒）并保持原始宽高比。",
        "元の比率を保ったまま画像を最大3秒のループGIFにアニメーション化します。",
        "Anima uma imagem em um GIF curto (até 3 s) preservando a proporção.",
        "Animiert ein Bild als kurzes GIF (bis 3 s) unter Beibehaltung des Seitenverhältnisses.",
    ),
    "Genera un vídeo con IA desde texto o imagen (Mischief, Grok 1.5 Lite, Veo 3.1 Lite).": (
        "Generate an AI video from text or image (Mischief, Grok 1.5 Lite, Veo 3.1 Lite).",
        "Génère une vidéo IA depuis texte ou image (Mischief, Grok 1.5 Lite, Veo 3.1 Lite).",
        "从文本或图片生成 AI 视频（Mischief、Grok 1.5 Lite、Veo 3.1 Lite）。",
        "テキストや画像からAI動画を生成します（Mischief・Grok 1.5 Lite・Veo 3.1 Lite）。",
        "Gera um vídeo com IA a partir de texto ou imagem (Mischief, Grok 1.5 Lite, Veo 3.1 Lite).",
        "Erzeugt ein KI-Video aus Text oder Bild (Mischief, Grok 1.5 Lite, Veo 3.1 Lite).",
    ),
    "Anima una imagen en un GIF corto (hasta 3 s) listo para guardar en Discord.": (
        "Animate an image into a short GIF (up to 3 s) ready to save in Discord.",
        "Anime une image en GIF court (jusqu'à 3 s) prêt pour Discord.",
        "将图片动画化为适合 Discord 收藏的短 GIF（最长 3 秒）。",
        "画像を最大3秒のループGIFにアニメーション化します。",
        "Anima uma imagem em um GIF curto (até 3 s) pronto para salvar no Discord.",
        "Animiert ein Bild als kurzes GIF (bis 3 s) für Discord.",
    ),
    "Edita o fusiona 1 o 2 fotos reales con Gemini Image / NVIDIA.": (
        "Edit or merge 1–2 photos using Gemini Image / NVIDIA.",
        "Modifie ou fusionne 1 ou 2 photos avec Gemini Image / NVIDIA.",
        "使用 Gemini Image / NVIDIA 编辑或融合 1–2 张照片。",
        "Gemini Image / NVIDIAで1〜2枚の写真を編集・合成します。",
        "Edita ou mescla 1 ou 2 fotos com Gemini Image / NVIDIA.",
        "Bearbeitet oder kombiniert 1–2 Fotos mit Gemini Image / NVIDIA.",
    ),
    "Convierte texto a voz neuronal (MP3) en 20 idiomas.": (
        "Convert text to neural speech (MP3) in 20 languages.",
        "Convertit du texte en voix neuronale (MP3) dans 20 langues.",
        "将文本转换为 20 种语言的神经网络语音 (MP3)。",
        "20言語対応のニューラル音声合成（MP3）を生成します。",
        "Converte texto em voz neural (MP3) em 20 idiomas.",
        "Wandelt Text in neuronale Sprache (MP3) in 20 Sprachen um.",
    ),
    "Transcribe vídeos de YouTube o archivos de audio/vídeo (.mp4, .mp3, .ogg, .wav...).": (
        "Transcribe YouTube videos or audio/video files (.mp4, .mp3, .ogg...).",
        "Transcrit des vidéos YouTube ou fichiers audio/vidéo (.mp4, .mp3...).",
        "转录 YouTube 视频或音视频文件（.mp4, .mp3, .ogg, .wav...）。",
        "YouTube動画や音声・動画ファイル（.mp4/.mp3等）を文字起こしします。",
        "Transcreve vídeos do YouTube ou arquivos de áudio/vídeo.",
        "Transkribiert YouTube-Videos oder Audio-/Videodateien.",
    ),
    "Traduce texto a 25 idiomas con detección automática de idioma origen.": (
        "Translate text into 25 languages with auto language detection.",
        "Traduit du texte en 25 langues avec détection automatique.",
        "将文本翻译成 25 种语言并自动检测源语言。",
        "言語を自動検出し、25言語へテキストを翻訳します。",
        "Traduz texto para 25 idiomas com detecção automática.",
        "Übersetzt Text in 25 Sprachen mit automatischer Spracherkennung.",
    ),
    "Resume con IA los últimos mensajes de un canal o hilo del servidor.": (
        "Summarize recent messages in a server channel or thread with AI.",
        "Résume avec l'IA les derniers messages d'un salon ou fil du serveur.",
        "使用 AI 总结服务器频道或子区的近期消息。",
        "サーバーのチャンネルやスレッドの最新メッセージをAIで要約します。",
        "Resume com IA as últimas mensagens de um canal ou tópico.",
        "Fasst aktuelle Nachrichten eines Kanals oder Threads per KI zusammen.",
    ),
    # commands.py (comandos principales)
    "Pregunta a la IA; busca en la web con web:si.": (
        "Ask the AI; search the web with web:si.",
        "Pose une question à l'IA ; recherche web avec web:si.",
        "向 AI 提问；使用 web:si 开启联网搜索。",
        "AIに質問します。web:si でWeb検索も利用できます。",
        "Pergunte à IA; pesquise na web com web:si.",
        "Frage die KI; Websuche aktivierbar mit web:si.",
    ),
    "Configura idioma (7 idiomas) y prefijo del servidor (solo admins).": (
        "Set server language (7 languages) and prefix (admins only).",
        "Configure la langue (7 langues) et le préfixe du serveur (admins).",
        "配置服务器语言（7 种语言）和前缀（仅管理员）。",
        "サーバーの言語（7言語）とプレフィックスを設定します（管理者のみ）。",
        "Configura o idioma (7 idiomas) e prefixo do servidor (admins).",
        "Legt Serversprache (7 Sprachen) und Präfix fest (nur Admins).",
    ),
    "Elige modelo; consulta precios, límites y emojis.": (
        "Choose AI model; view pricing, limits, and badges.",
        "Choisis ton modèle ; consulte tarifs, limites et badges.",
        "选择 AI 模型；查看价格、额度和标识。",
        "AIモデルを選択し、料金や上限を確認します。",
        "Escolha o modelo; veja preços, limites e badges.",
        "Wähle dein Modell; prüfe Preise, Limits und Badges.",
    ),
    "Elige cómo te habla: serio, amable, jodedor o personalizado ([PREMIUM]).": (
        "Choose bot tone: serio, amable, jodedor, or custom ([PREMIUM]).",
        "Choisis le ton : serio, amable, jodedor ou personnalisé ([PREMIUM]).",
        "选择对话语气：严肃、友善、调侃或自定义（[PREMIUM]）。",
        "話し方を選択：serio・amable・jodedor・カスタム（[PREMIUM]）。",
        "Escolha o tom: serio, amable, jodedor ou personalizado ([PREMIUM]).",
        "Wähle den Tonfall: serio, amable, jodedor oder eigen ([PREMIUM]).",
    ),
    "Activa o desactiva la escritura en tiempo real (exclusivo [PREMIUM]).": (
        "Toggle real-time streaming responses ([PREMIUM] only).",
        "Active ou désactive l'écriture en temps réel ([PREMIUM]).",
        "开启或关闭实时流式输出（[PREMIUM] 专属）。",
        "リアルタイムストリーミング出力を切り替えます（[PREMIUM]限定）。",
        "Ativa ou desativa a escrita em tempo real (exclusivo [PREMIUM]).",
        "Aktiviert oder deaktiviert Echtzeit-Streaming ([PREMIUM]).",
    ),
    "Latencia del bot y de la API.": (
        "Bot and API latency.",
        "Latence du bot et de l'API.",
        "查看机器人和 API 延迟。",
        "BotとAPIのレイテンシを表示します。",
        "Latência do bot e da API.",
        "Latenz von Bot und API.",
    ),
    "Uso del bot y estado del servicio.": (
        "Bot usage statistics and service status.",
        "Utilisation du bot et état du service.",
        "查看机器人使用情况与服务状态。",
        "Botの利用統計とサービス状態を表示します。",
        "Uso do bot e status do serviço.",
        "Bot-Nutzung und Dienststatus.",
    ),
    "Consulta tu rango, modelo, tono, cuotas e imágenes.": (
        "View your rank, model, tone, quotas, and image limits.",
        "Consulte ton rang, modèle, ton, quotas et images.",
        "查看你的等级、模型、语气、消息与图片额度。",
        "ランク・モデル・口調・クォータ・画像上限を確認します。",
        "Consulte seu cargo, modelo, tom, cotas e imagens.",
        "Zeigt Rang, Modell, Tonfall, Kontingente und Bildlimits.",
    ),
    "Tu memoria, contexto privado (DM), auto-compactación y exportación.": (
        "Your memory, private DM context, auto-compaction, and export.",
        "Ta mémoire, contexte MP, auto-compaction et export.",
        "管理你的记忆、私信上下文、自动压缩与导出。",
        "メモリ・DMコンテキスト・自動圧縮・エクスポートを管理します。",
        "Sua memória, contexto DM, autocompactação e exportação.",
        "Dein Speicher, privater DM-Kontext, Auto-Kompaktierung & Export.",
    ),
    "Borra toda tu memoria y el historial del chat privado (DM).": (
        "Clear all your saved memory and private DM history.",
        "Efface toute ta mémoire et l'historique du chat privé (MP).",
        "清除你的所有记忆与私信聊天记录。",
        "保存されたメモリとDM履歴をすべて削除します。",
        "Apaga toda a sua memória e o histórico de DM.",
        "Löscht deinen gesamten Speicher und den privaten DM-Verlauf.",
    ),
    "Guía de uso y comandos de Null.": (
        "Null usage guide and command directory.",
        "Guide d'utilisation et commandes de Null.",
        "Null 使用指南与命令列表。",
        "Nullの使い方ガイドとコマンド一覧。",
        "Guia de uso e comandos do Null.",
        "Bedienungsanleitung und Befehlsübersicht von Null.",
    ),
    "Alertas personales [PREMIUM] (cripto, acciones/stocks y temas).": (
        "Personal [PREMIUM] alerts (crypto, stocks, and news topics).",
        "Alertes personnelles [PREMIUM] (crypto, bourse et sujets).",
        "个人 [PREMIUM] 监控提醒（加密货币、股票与新闻主题）。",
        "個人アラート [PREMIUM]（仮想通貨・株式・トピック）。",
        "Alertas pessoais [PREMIUM] (cripto, ações e temas).",
        "Persönliche [PREMIUM]-Alarme (Krypto, Aktien & Themen).",
    ),
    "Avisa cuando una criptomoneda cruza un precio en Binance.": (
        "Alert when a cryptocurrency crosses a Binance price.",
        "Alerte quand une cryptomonnaie franchit un prix sur Binance.",
        "当加密货币突破 Binance 指定价格时发出提醒。",
        "仮想通貨がBinanceの目標価格に達したら通知します。",
        "Avisa quando uma criptomoeda atingir um preço na Binance.",
        "Benachrichtigt, wenn eine Kryptowährung einen Binance-Preis erreicht.",
    ),
    "Avisa cuando una acción, ETF, índice o divisa cruza un precio (Yahoo Finance).": (
        "Alert when a stock, ETF, index, or FX crosses a price.",
        "Alerte quand une action, ETF ou devise franchit un prix.",
        "当股票、ETF、指数或汇率触及目标价时提醒。",
        "株式・ETF・指数・為替が目標価格に達したら通知します。",
        "Avisa quando uma ação, ETF, índice ou moeda cruzar um preço.",
        "Benachrichtigt bei Preisalarm für Aktie, ETF, Index oder Währung.",
    ),
    "Resumen periódico automático de noticias sobre un tema.": (
        "Automatic periodic news summary on a topic.",
        "Résumé automatique périodique d'actualités sur un sujet.",
        "定期自动推送指定主题的新闻摘要。",
        "指定トピックのニュースを自動で定期要約します。",
        "Resumo periódico automático de notícias sobre um tema.",
        "Automatische regelmäßige Nachrichtenzusammenfassung zu einem Thema.",
    ),
    "Muestra tus alertas activas.": (
        "Show your active alerts.",
        "Affiche tes alertes actives.",
        "显示你当前活跃的提醒。",
        "有効なアラートを表示します。",
        "Mostra seus alertas ativos.",
        "Zeigt deine aktiven Alarme.",
    ),
    "Elimina una alerta activa por ID.": (
        "Delete an active alert by ID.",
        "Supprime une alerte active par ID.",
        "按 ID 删除一条活跃提醒。",
        "IDを指定して有効なアラートを削除します。",
        "Remove um alerta ativo pelo ID.",
        "Löscht einen aktiven Alarm anhand seiner ID.",
    ),
    "Agente de investigación profunda [PREMIUM] con Tavily y razonamiento medium/high.": (
        "Deep research [PREMIUM] agent with Tavily & medium/high reasoning.",
        "Agent de recherche approfondie [PREMIUM] avec Tavily.",
        "搭载 Tavily 与中/高推理模式的深度研究代理 [PREMIUM]。",
        "Tavilyと中/高推論を備えた深掘り調査エージェント [PREMIUM]。",
        "Agente de pesquisa profunda [PREMIUM] com Tavily e raciocínio.",
        "Tiefenrecherche-Agent [PREMIUM] mit Tavily & Reasoning.",
    ),
    "Ranking semanal y mensual de mensajes y tiempo en voz (solo admins).": (
        "Weekly/monthly message and voice activity rankings (admins).",
        "Classement hebdo/mensuel des messages et du vocal (admins).",
        "每周/每月消息与语音频道排行榜（仅管理员）。",
        "週間・月間のメッセージおよびボイス活動ランキング（管理者）。",
        "Ranking semanal e mensal de mensagens e voz (admins).",
        "Wöchentliches/monatliches Nachrichten- & Sprachranking (Admins).",
    ),
    "Personaje de roleplay con IA vía webhook (gratis o Abliterated/NSFW [PREMIUM] · admins).": (
        "AI roleplay character via webhook (free or [PREMIUM] · admins).",
        "Personnage roleplay IA via webhook (gratuit ou [PREMIUM] · admins).",
        "通过 Webhook 运行的 AI 角色扮演（免费或 [PREMIUM] · 管理员）。",
        "Webhook経由のAIロールプレイキャラクター（無料/[PREMIUM]・管理者）。",
        "Personagem de roleplay com IA via webhook (grátis ou [PREMIUM]).",
        "KI-Rollenspielcharakter via Webhook (kostenlos oder [PREMIUM]).",
    ),
    "Bienvenidas cortas con IA gratis vía webhook con personalidad (solo admins).": (
        "Free short AI welcomes via webhook with personality (admins).",
        "Bienvenues courtes par IA via webhook (admins uniquement).",
        "通过 Webhook 发送个性化 AI 欢迎语（仅管理员）。",
        "Webhook経由の個性付きAIウェルカムメッセージ（管理者のみ）。",
        "Boas-vindas curtas com IA via webhook com personalidade (admins).",
        "Kostenlose kurze KI-Willkommensgrüße via Webhook (nur Admins).",
    ),
    "Registra prompts y uso de IA de este servidor en un canal de logs (solo admins).": (
        "Log server AI prompts and usage to a log channel (admins).",
        "Enregistre les prompts et l'usage IA dans un salon de logs (admins).",
        "将本服务器的 AI 提示与使用记录发送到日志频道（仅管理员）。",
        "サーバーのAIプロンプトと利用履歴をログチャンネルに記録（管理者）。",
        "Registra prompts e uso de IA do servidor em um canal de logs.",
        "Protokolliert KI-Prompts und Nutzung in einem Log-Kanal (Admins).",
    ),
    "Admin: autoriza un usuario por su ID de Discord.": (
        "Admin: authorize a user by Discord ID.",
        "Admin : autorise un utilisateur par son ID Discord.",
        "管理员：按 Discord ID 授权用户。",
        "管理者：Discord IDでユーザーを許可します。",
        "Admin: autoriza um usuário pelo ID do Discord.",
        "Admin: Autorisiert einen Benutzer per Discord-ID.",
    ),
    "Admin: retira acceso a un usuario.": (
        "Admin: revoke access from a user.",
        "Admin : retire l'accès à un utilisateur.",
        "管理员：撤销用户的访问权限。",
        "管理者：ユーザーのアクセス権を取り消します。",
        "Admin: remove o acesso de um usuário.",
        "Admin: Entzieht einem Benutzer den Zugriff.",
    ),
    "Banea a un usuario; le avisa con la razón (solo admin).": (
        "Ban a user from the bot with a reason (admin only).",
        "Bannit un utilisateur du bot avec motif (admin).",
        "封禁机器人用户并发送原因（仅管理员）。",
        "理由を通知してユーザーをBotからBANします（管理者）。",
        "Bane um usuário do bot com motivo (somente admin).",
        "Bannt einen Benutzer vom Bot mit Grund (nur Admin).",
    ),
    "Levanta el baneo de un usuario (solo admin).": (
        "Unban a user from the bot (admin only).",
        "Lève le bannissement d'un utilisateur (admin).",
        "解除用户的机器人封禁（仅管理员）。",
        "ユーザーのBot BANを解除します（管理者）。",
        "Remove o banimento de um usuário (somente admin).",
        "Hebt den Bot-Bann eines Benutzers auf (nur Admin).",
    ),
    "Administración de Null": (
        "Null administration",
        "Administration de Null",
        "Null 后台管理",
        "Null管理コマンド",
        "Administração do Null",
        "Null-Verwaltung",
    ),
    "Lista los comandos de administración.": (
        "List administration commands.",
        "Liste les commandes d'administration.",
        "列出管理命令。",
        "管理コマンド一覧を表示します。",
        "Lista os comandos de administração.",
        "Listet Verwaltungsbefehle auf.",
    ),
    "Métricas globales, gráfica de uso y estado de APIs (solo admin).": (
        "Global metrics, usage chart, and API status (admin only).",
        "Métriques globales, graphique et état des APIs (admin).",
        "全局指标、使用图表与 API 状态（仅管理员）。",
        "全体統計・利用グラフ・API状態を表示（管理者）。",
        "Métricas globais, gráfico de uso e status de APIs (admin).",
        "Globale Metriken, Nutzungsdiagramm & API-Status (Admin).",
    ),
    "Lista autorizados y consumo reciente.": (
        "List authorized users and recent usage.",
        "Liste les utilisateurs autorisés et l'usage récent.",
        "列出已授权用户及近期使用量。",
        "許可ユーザーと最近の利用状況を一覧表示します。",
        "Lista autorizados e consumo recente.",
        "Listet autorisierte Benutzer und letzte Nutzung auf.",
    ),
    "Asigna rango [PREMIUM] o vuelve a [FREEMIUM].": (
        "Set [PREMIUM] rank or revert to [FREEMIUM].",
        "Attribue le rang [PREMIUM] ou revient à [FREEMIUM].",
        "设置 [PREMIUM] 等级或恢复为 [FREEMIUM]。",
        "[PREMIUM]ランクを付与、または[FREEMIUM]に戻します。",
        "Atribui cargo [PREMIUM] ou volta para [FREEMIUM].",
        "Vergibt [PREMIUM]-Rang oder setzt auf [FREEMIUM] zurück.",
    ),
    "Aumenta/ajusta cuota de mensajes; 0 restablece el valor general.": (
        "Adjust message quota; 0 resets to global default.",
        "Ajuste le quota de messages ; 0 réinitialise la valeur.",
        "调整消息额度；设为 0 恢复全局默认值。",
        "メッセージ上限を調整します（0で既定値に戻す）。",
        "Ajusta a cota de mensagens; 0 restaura o padrão.",
        "Passt Nachrichtenkontingent an; 0 setzt Standard zurück.",
    ),
    "Limpia la cuota de tokens y mensajes de 5 horas de un usuario.": (
        "Reset a user's 5-hour token and message quota.",
        "Réinitialise le quota 5h de tokens et messages d'un utilisateur.",
        "清除用户的 5 小时代币与消息额度。",
        "ユーザーの5時間トークン・メッセージ上限をリセットします。",
        "Limpa a cota de tokens e mensagens de 5 horas de um usuário.",
        "Setzt 5-Stunden-Token- und Nachrichtenkontingent zurück.",
    ),
    "Banea a un usuario únicamente de los modelos Abliterated (puede seguir usando los normales).": (
        "Ban a user from Abliterated models only (normal models remain).",
        "Bannit un utilisateur des modèles Abliterated uniquement.",
        "仅禁止用户使用 Abliterated 模型（仍可用普通模型）。",
        "Abliteratedモデルのみ利用禁止にします（通常モデルは可）。",
        "Bane um usuário apenas dos modelos Abliterated.",
        "Sperrt Benutzer nur für Abliterated-Modelle.",
    ),
    "Levanta el baneo de modelos Abliterated a un usuario.": (
        "Lift an Abliterated model ban for a user.",
        "Lève le bannissement des modèles Abliterated.",
        "解除用户的 Abliterated 模型封禁。",
        "ユーザーのAbliteratedモデル利用禁止を解除します。",
        "Remove o banimento de modelos Abliterated de um usuário.",
        "Hebt die Sperre für Abliterated-Modelle auf.",
    ),
    "Limpia strikes de moderación de imágenes y desbloquea al usuario.": (
        "Clear image moderation strikes and unblock the user.",
        "Efface les avertissements d'images et débloque l'utilisateur.",
        "清除图片审核警告并解除用户封锁。",
        "画像モデレーション違反履歴を消去し制限を解除します。",
        "Limpa strikes de moderação de imagens e desbloqueia o usuário.",
        "Löscht Bildmoderations-Strikes und entsperrt den Benutzer.",
    ),
    "Reinicia la Agentic quota (10 usos / 30 días) de un usuario.": (
        "Reset a user's Agentic quota (10 uses / 30 days).",
        "Réinitialise le quota Agentic (10 usages / 30 j).",
        "重置用户的 Agentic 额度（30 天 10 次）。",
        "ユーザーのAgenticクォータ（30日10回）をリセットします。",
        "Reinicia a cota Agentic (10 usos / 30 dias) de um usuário.",
        "Setzt das Agentic-Kontingent (10/30 Tage) zurück.",
    ),
    "Abre el popup interactivo para configurar el ranking semanal y mensual.": (
        "Open interactive setup for weekly and monthly rankings.",
        "Ouvre la fenêtre de config du classement hebdo et mensuel.",
        "打开交互式弹窗配置每周和每月排行榜。",
        "週間・月間ランキングの対話設定を開きます。",
        "Abre o popup para configurar o ranking semanal e mensal.",
        "Öffnet Einrichtung für Wochen- und Monatsrankings.",
    ),
    "Abre el panel con vista previa en vivo y popups para personalizar el embed.": (
        "Open live preview panel to customize the ranking embed.",
        "Ouvre l'aperçu en direct pour personnaliser l'embed.",
        "打开实时预览面板以自定义排行榜嵌入卡片。",
        "ライブプレビュー付きでランキング埋め込みを編集します。",
        "Abre o painel com prévia ao vivo para personalizar o embed.",
        "Öffnet Live-Vorschau zum Anpassen des Ranking-Embeds.",
    ),
    "Muestra el ranking actual o del periodo anterior.": (
        "Show the current or previous period ranking.",
        "Affiche le classement actuel ou de la période précédente.",
        "显示当前或上一周期的排行榜。",
        "現在または前期のランキングを表示します。",
        "Mostra o ranking atual ou do período anterior.",
        "Zeigt das aktuelle oder vorherige Ranking.",
    ),
    "Publica ahora el ranking semanal o mensual directamente en el canal.": (
        "Post the weekly or monthly ranking to the channel now.",
        "Publie maintenant le classement hebdo ou mensuel.",
        "立即在频道中发布每周或每月排行榜。",
        "週間・月間ランキングを今すぐチャンネルに投稿します。",
        "Publica agora o ranking semanal ou mensal no canal.",
        "Veröffentlicht das Ranking sofort im Kanal.",
    ),
    "Muestra la configuración, horarios y actividad registrada del ranking.": (
        "Show ranking config, schedules, and recorded activity.",
        "Affiche la config, les horaires et l'activité du classement.",
        "显示排行榜配置、计划时间与已记录活动。",
        "ランキング設定・スケジュール・記録活動を表示します。",
        "Mostra configuração, horários e atividade do ranking.",
        "Zeigt Ranking-Konfiguration, Zeitpläne und Aktivität.",
    ),
    "Abre el popup para asignar un rol automático al Top 1 o al Top 3.": (
        "Open popup to auto-assign a role to Top 1 or Top 3.",
        "Ouvre le popup pour attribuer un rôle au Top 1 ou Top 3.",
        "打开弹窗为前 1 名或前 3 名自动分配身份组。",
        "Top 1またはTop 3への自動ロール付与を設定します。",
        "Abre popup para dar cargo automático ao Top 1 ou Top 3.",
        "Öffnet Popup für automatische Rollen an Top 1 oder Top 3.",
    ),
    "Abre el popup para elegir canales de texto o voz excluidos del ranking.": (
        "Open popup to exclude text or voice channels from ranking.",
        "Ouvre le popup pour exclure des salons du classement.",
        "打开弹窗选择排除在排行榜之外的文字或语音频道。",
        "ランキング対象外にするテキスト・ボイスチャンネルを選択。",
        "Abre popup para excluir canais de texto ou voz do ranking.",
        "Öffnet Popup zum Ausschließen von Kanälen aus dem Ranking.",
    ),
    "Fuerza el reinicio de la leaderboard (semanal, mensual o todo).": (
        "Force reset the leaderboard (weekly, monthly, or all).",
        "Force la réinitialisation du classement (hebdo, mensuel, tout).",
        "强制重置排行榜（每周、每月或全部）。",
        "ランキングを強制リセットします（週間・月間・すべて）。",
        "Força o reinício do ranking (semanal, mensal ou tudo).",
        "Erzwingt Reset der Rangliste (wöchentlich, monatlich, alle).",
    ),
    "Desactiva la publicación automática semanal, mensual o ambas.": (
        "Disable automatic weekly, monthly, or both ranking posts.",
        "Désactive la publication auto hebdo, mensuelle ou les deux.",
        "关闭每周、每月或全部排行榜自动发布。",
        "週間・月間または両方の自動投稿を無効にします。",
        "Desativa a publicação automática semanal, mensal ou ambas.",
        "Deaktiviert automatische Wochen-/Monatsveröffentlichungen.",
    ),
    "Muestra el ranking de bumps (Disboard) de este servidor.": (
        "Show this server's Disboard bump leaderboard.",
        "Affiche le classement des bumps (Disboard) du serveur.",
        "显示本服务器的 Disboard 顶帖排行榜。",
        "このサーバーのDisboard Bumpランキングを表示します。",
        "Mostra o ranking de bumps (Disboard) deste servidor.",
        "Zeigt die Disboard-Bump-Rangliste dieses Servers.",
    ),
    "Configura o consulta el ranking de bumps en vivo, roles Top 1-3 y panel (admins).": (
        "Set up or view live bump ranking, Top 1-3 roles & panel (admins).",
        "Configure ou affiche le classement bumps en direct et rôles Top 1-3.",
        "配置或查看实时顶帖排行、前 1-3 名身份组与面板（管理员）。",
        "ライブBumpランキング・上位1〜3位ロール・パネルを設定/表示。",
        "Configura ou vê o ranking de bumps ao vivo, cargos Top 1-3 e painel.",
        "Live-Bump-Ranking, Top-1-3-Rollen & Panel einrichten/ansehen.",
    ),
    "Abre el popup para configurar canal, modelo, nombre, personalidad y objetivo.": (
        "Open setup popup for channel, model, name, persona, and goal.",
        "Ouvre le popup de config du salon, modèle et personnalité.",
        "打开弹窗配置频道、模型、名称、性格与目标。",
        "チャンネル・モデル・名前・性格・目的の設定を開きます。",
        "Abre popup para configurar canal, modelo, nome e persona.",
        "Öffnet Setup für Kanal, Modell, Name, Persona und Ziel.",
    ),
    "Abre el panel de control de un canal de roleplay ya configurado.": (
        "Open the control panel for a configured roleplay channel.",
        "Ouvre le panneau de contrôle d'un salon roleplay configuré.",
        "打开已配置角色扮演频道的控制面板。",
        "設定済みロールプレイチャンネルの管理パネルを開きます。",
        "Abre o painel de controle de um canal de roleplay.",
        "Öffnet Kontrollpanel eines konfigurierten Rollenspielkanals.",
    ),
    "Lista todos los canales de roleplay configurados en este servidor.": (
        "List all configured roleplay channels in this server.",
        "Liste tous les salons roleplay configurés sur ce serveur.",
        "列出此服务器中所有已配置的角色扮演频道。",
        "このサーバーの全ロールプレイチャンネルを一覧表示します。",
        "Lista todos os canais de roleplay configurados no servidor.",
        "Listet alle konfigurierten Rollenspielkanäle des Servers auf.",
    ),
    "Reinicia la memoria global, personal o total de un canal de roleplay.": (
        "Reset global, personal, or all memory of a roleplay channel.",
        "Réinitialise la mémoire globale, personnelle ou totale.",
        "重置角色扮演频道的全局、个人或全部记忆。",
        "ロールプレイチャンネルの全体・個人・全メモリをリセット。",
        "Reinicia a memória global, pessoal ou total do roleplay.",
        "Setzt globalen, persönlichen oder gesamten Rollenspielspeicher zurück.",
    ),
    "Elimina la configuración de roleplay de un canal.": (
        "Delete roleplay configuration for a channel.",
        "Supprime la configuration roleplay d'un salon.",
        "删除频道的角色扮演配置。",
        "チャンネルのロールプレイ設定を削除します。",
        "Remove a configuração de roleplay de um canal.",
        "Löscht die Rollenspielkonfiguration eines Kanals.",
    ),
    "Abre el popup para configurar el webhook y personalidad de bienvenidas con IA.": (
        "Open setup popup for AI welcome webhook and personality.",
        "Ouvre le popup de config du webhook et style des bienvenues IA.",
        "打开弹窗配置 AI 欢迎语 Webhook 与个性风格。",
        "AIウェルカムのWebhookと個性を設定します。",
        "Abre popup para configurar webhook e persona de boas-vindas.",
        "Öffnet Setup für KI-Willkommens-Webhook und Persönlichkeit.",
    ),
    "Muestra la configuración y controles de las bienvenidas con IA.": (
        "Show AI welcome configuration and controls.",
        "Affiche la configuration et les contrôles des bienvenues IA.",
        "显示 AI 欢迎语配置与控制面板。",
        "AIウェルカムの設定と操作パネルを表示します。",
        "Mostra a configuração e controles das boas-vindas com IA.",
        "Zeigt Konfiguration und Steuerung der KI-Willkommensgrüße.",
    ),
    "Envía una bienvenida de prueba generada por IA en el canal configurado.": (
        "Send a test AI-generated welcome message to the channel.",
        "Envoie un message de bienvenue IA de test dans le salon.",
        "在配置的频道中发送测试 AI 欢迎消息。",
        "設定チャンネルにテスト用のAIウェルカムを送信します。",
        "Envia uma mensagem de teste de boas-vindas com IA no canal.",
        "Sendet eine KI-Test-Willkommensnachricht im Kanal.",
    ),
    "Desactiva las bienvenidas automáticas con IA en este servidor.": (
        "Disable automatic AI welcome messages in this server.",
        "Désactive les bienvenues automatiques par IA sur ce serveur.",
        "关闭此服务器的自动 AI 欢迎消息。",
        "このサーバーの自動AIウェルカムを無効にします。",
        "Desativa as boas-vindas automáticas com IA neste servidor.",
        "Deaktiviert automatische KI-Willkommensgrüße auf diesem Server.",
    ),
    "Abre el popup para elegir el canal de logs de prompts del servidor.": (
        "Open popup to choose the server AI prompt log channel.",
        "Ouvre le popup pour choisir le salon de logs de prompts.",
        "打开弹窗选择服务器 AI 提示日志频道。",
        "AIプロンプトログ用チャンネルを選択するポップアップを開きます。",
        "Abre popup para escolher o canal de logs de prompts.",
        "Öffnet Popup zur Wahl des Prompt-Log-Kanals.",
    ),
    "Activa los logs de prompts en el canal configurado de este servidor.": (
        "Enable prompt logging in the configured server channel.",
        "Active les logs de prompts dans le salon configuré.",
        "在已配置的频道中启用提示日志记录。",
        "設定チャンネルでのプロンプトログ記録を有効にします。",
        "Ativa os logs de prompts no canal configurado do servidor.",
        "Aktiviert Prompt-Logs im konfigurierten Serverkanal.",
    ),
    "Desactiva temporalmente los logs de prompts en este servidor.": (
        "Temporarily disable prompt logging in this server.",
        "Désactive temporairement les logs de prompts sur ce serveur.",
        "暂时停用此服务器的提示日志记录。",
        "このサーバーのプロンプトログ記録を一時無効にします。",
        "Desativa temporariamente os logs de prompts neste servidor.",
        "Deaktiviert Prompt-Logs vorübergehend auf diesem Server.",
    ),
    "Muestra el estado y controles de `/logs` en este servidor.": (
        "Show `/logs` status and controls for this server.",
        "Affiche l'état et les contrôles de `/logs` sur ce serveur.",
        "显示此服务器的 `/logs` 状态与控制项。",
        "このサーバーの `/logs` 状態と操作を表示します。",
        "Mostra o status e controles de `/logs` neste servidor.",
        "Zeigt Status und Steuerung von `/logs` auf diesem Server.",
    ),
    # security/commands.py (grupos y subcomandos de seguridad)
    "Centro de seguridad, auditoría IA e instalación de Null": (
        "Null security hub, AI audit, and setup wizard",
        "Centre de sécurité, audit IA et installation de Null",
        "Null 安全中心、AI 安全审计与安装向导",
        "Nullセキュリティセンター・AI監査・セットアップ",
        "Central de segurança, auditoria IA e instalação do Null",
        "Null-Sicherheitszentrale, KI-Audit und Einrichtung",
    ),
    "Abre el asistente interactivo de instalación de seguridad": (
        "Open the interactive security setup wizard",
        "Ouvre l'assistant interactif d'installation de sécurité",
        "打开交互式安全配置向导",
        "対話型セキュリティセットアップウィザードを開きます",
        "Abre o assistente interativo de instalação de segurança",
        "Öffnet den interaktiven Sicherheitseinrichtungs-Assistenten",
    ),
    "Muestra el resumen general de seguridad del servidor": (
        "Show the server's overall security summary",
        "Affiche le résumé général de sécurité du serveur",
        "显示服务器总体安全概览",
        "サーバー全体のセキュリティ概要を表示します",
        "Mostra o resumo geral de segurança do servidor",
        "Zeigt die allgemeine Sicherheitsübersicht des Servers",
    ),
    "Ejecuta una auditoría de seguridad del servidor con IA": (
        "Run an AI-powered server security audit",
        "Lance un audit de sécurité du serveur avec l'IA",
        "使用 AI 运行服务器安全审计",
        "AIによるサーバーセキュリティ監査を実行します",
        "Executa uma auditoria de segurança do servidor com IA",
        "Führt ein KI-gestütztes Server-Sicherheitsaudit aus",
    ),
    "Busca comandos de seguridad mediante lenguaje natural": (
        "Search security commands using natural language",
        "Recherche des commandes de sécurité en langage naturel",
        "通过自然语言搜索安全命令",
        "自然言語でセキュリティコマンドを検索します",
        "Busca comandos de segurança usando linguagem natural",
        "Sucht Sicherheitsbefehle per natürlicher Sprache",
    ),
    "Consulta el estado de los proveedores de IA de seguridad": (
        "Check security AI provider status",
        "Consulte l'état des fournisseurs d'IA de sécurité",
        "查看安全 AI 服务商状态",
        "セキュリティAIプロバイダーの状態を確認します",
        "Consulta o status dos provedores de IA de segurança",
        "Prüft den Status der Sicherheits-KI-Anbieter",
    ),
    "Activa o desactiva las alertas por DM al dueño del servidor": (
        "Toggle DM alerts to the server owner",
        "Active ou désactive les alertes par MP au propriétaire",
        "开启或关闭向服务器所有者的私信警报",
        "サーバー所有者へのDMアラートを切り替えます",
        "Ativa ou desativa alertas por DM ao dono do servidor",
        "Aktiviert oder deaktiviert DM-Warnungen an den Serverbesitzer",
    ),
    "Define o limpia el canal unificado de logs de seguridad": (
        "Set or clear the unified security log channel",
        "Définit ou efface le salon unifié des logs de sécurité",
        "设置或清除统一安全日志频道",
        "統合セキュリティログチャンネルを設定または解除します",
        "Define ou limpa o canal unificado de logs de segurança",
        "Setzt oder leert den zentralen Sicherheits-Log-Kanal",
    ),
    "Protección antinuke, límites, castigos y panel de control": (
        "Antinuke protection, limits, punishments, and control panel",
        "Protection antinuke, limites, sanctions et panneau de contrôle",
        "反核爆保护、阈值、惩罚与控制面板",
        "アンチニューク保護・上限・処罰・コントロールパネル",
        "Proteção antinuke, limites, punições e painel de controle",
        "Antinuke-Schutz, Limits, Strafen und Kontrollpanel",
    ),
    "Muestra la configuración y estado actual del antinuke": (
        "Show current antinuke settings and status",
        "Affiche la configuration et l'état actuel de l'antinuke",
        "显示当前反核爆配置与状态",
        "アンチニュークの現在の設定と状態を表示します",
        "Mostra a configuração e o status atual do antinuke",
        "Zeigt aktuelle Antinuke-Einstellungen und Status",
    ),
    "Activa el motor antinuke en este servidor": (
        "Enable the antinuke engine in this server",
        "Active le moteur antinuke sur ce serveur",
        "在此服务器启用反核爆引擎",
        "このサーバーでアンチニュークを有効にします",
        "Ativa o motor antinuke neste servidor",
        "Aktiviert die Antinuke-Engine auf diesem Server",
    ),
    "Desactiva el motor antinuke en este servidor": (
        "Disable the antinuke engine in this server",
        "Désactive le moteur antinuke sur ce serveur",
        "在此服务器禁用反核爆引擎",
        "このサーバーでアンチニュークを無効にします",
        "Desativa o motor antinuke neste servidor",
        "Deaktiviert die Antinuke-Engine auf diesem Server",
    ),
    "Aplica un perfil predefinido de límites antinuke": (
        "Apply a preset antinuke threshold profile",
        "Applique un profil prédéfini de limites antinuke",
        "应用预设的反核爆阈值配置档",
        "事前定義のアンチニュークプロファイルを適用します",
        "Aplica um perfil predefinido de limites antinuke",
        "Wendet ein vordefiniertes Antinuke-Limitprofil an",
    ),
    "Configura el castigo global del antinuke": (
        "Configure the global antinuke punishment",
        "Configure la sanction globale de l'antinuke",
        "配置反核爆全局惩罚方式",
        "アンチニュークの全体処罰を設定します",
        "Configura a punição global do antinuke",
        "Konfiguriert die globale Antinuke-Strafe",
    ),
    "Configura un castigo específico para una acción": (
        "Configure a specific punishment for an action",
        "Configure une sanction spécifique pour une action",
        "为指定操作设置单独惩罚",
        "特定のアクションに対する処罰を設定します",
        "Configura uma punição específica para uma ação",
        "Konfiguriert eine bestimmte Strafe für eine Aktion",
    ),
    "Ajusta el límite permitido para una acción destructiva": (
        "Set the allowed threshold for a destructive action",
        "Ajuste la limite autorisée pour une action destructive",
        "调整破坏性操作的允许阈值",
        "破壊的アクションの許容上限を調整します",
        "Ajusta o limite permitido para uma ação destrutiva",
        "Passt das zulässige Limit für eine destruktive Aktion an",
    ),
    "Activa o desactiva la expulsión automática de bots no autorizados": (
        "Toggle automatic kicking of unauthorized bots",
        "Active ou désactive l'expulsion auto des bots non autorisés",
        "开启或关闭自动踢出未授权机器人",
        "未承認Botの自動キックを切り替えます",
        "Ativa ou desativa a expulsão automática de bots não autorizados",
        "Schaltet automatisches Kicken nicht autorisierter Bots um",
    ),
    "Activa o desactiva la reversión automática de cambios": (
        "Toggle automatic reversion of unauthorized changes",
        "Active ou désactive l'annulation automatique des changements",
        "开启或关闭未授权更改的自动还原",
        "不正な変更の自動復元を切り替えます",
        "Ativa ou desativa a reversão automática de alterações",
        "Schaltet automatisches Zurücksetzen von Änderungen um",
    ),
    "Controla el modo ataque de emergencia del antinuke": (
        "Control antinuke emergency attack mode",
        "Contrôle le mode attaque d'urgence de l'antinuke",
        "控制反核爆紧急攻击模式",
        "アンチニュークの緊急攻撃モードを制御します",
        "Controla o modo ataque de emergência do antinuke",
        "Steuert den Antinuke-Notfall-Angriffsmodus",
    ),
    "Pausa temporalmente el antinuke para cambios legítimos": (
        "Temporarily pause antinuke for legitimate changes",
        "Met en pause temporairement l'antinuke pour des changements légitimes",
        "在进行合法维护时临时暂停反核爆",
        "正当な作業のためアンチニュークを一時停止します",
        "Pausa temporariamente o antinuke para alterações legítimas",
        "Pausiert Antinuke vorübergehend für legitime Änderungen",
    ),
    "Gestiona excepciones para menciones @everyone y @here": (
        "Manage exceptions for @everyone and @here mentions",
        "Gère les exceptions pour les mentions @everyone et @here",
        "管理 @everyone 和 @here 提及的豁免名单",
        "@everyone・@hereメンションの例外を管理します",
        "Gerencia exceções para menções @everyone e @here",
        "Verwaltet Ausnahmen für @everyone- und @here-Erwähnungen",
    ),
    "Configura o desactiva el canal de logs del antinuke": (
        "Set or disable the antinuke log channel",
        "Configure ou désactive le salon de logs antinuke",
        "设置或禁用反核爆日志频道",
        "アンチニュークのログチャンネルを設定または無効にします",
        "Configura ou desativa o canal de logs do antinuke",
        "Setzt oder deaktiviert den Antinuke-Log-Kanal",
    ),
    "Define o quita el rol de alertas del antinuke": (
        "Set or remove the antinuke alert role",
        "Définit ou retire le rôle d'alertes antinuke",
        "设置或移除反核爆警报身份组",
        "アンチニュークのアラートロールを設定または解除します",
        "Define ou remove o cargo de alertas do antinuke",
        "Setzt oder entfernt die Antinuke-Warnrolle",
    ),
    "Configura o consulta los roles de cuarentena y alerta": (
        "Configure or view quarantine and alert roles",
        "Configure ou consulte les rôles de quarantaine et d'alerte",
        "配置或查看隔离与警报身份组",
        "隔離ロールとアラートロールを設定・確認します",
        "Configura ou consulta os cargos de quarentena e alerta",
        "Konfiguriert oder zeigt Quarantäne- und Warnrollen",
    ),
    "Abre el panel interactivo de configuración del antinuke": (
        "Open the interactive antinuke settings panel",
        "Ouvre le panneau interactif de configuration antinuke",
        "打开交互式反核爆设置面板",
        "対話型アンチニューク設定パネルを開きます",
        "Abre o painel interativo de configuração do antinuke",
        "Öffnet das interaktive Antinuke-Einstellungspanel",
    ),
    "Protección antiraid contra ingresos masivos y cuentas nuevas": (
        "Antiraid protection against mass joins and new accounts",
        "Protection antiraid contre les arrivées massives et nouveaux comptes",
        "防大规模加入与新账号袭击的反袭击保护",
        "大量参加や新規アカウントを防ぐアンチレイド保護",
        "Proteção antiraid contra entradas em massa e contas novas",
        "Antiraid-Schutz vor Massenbeitritten und neuen Konten",
    ),
    "Muestra la configuración y estado actual del antiraid": (
        "Show current antiraid settings and status",
        "Affiche la configuration et l'état actuel de l'antiraid",
        "显示当前反袭击配置与状态",
        "アンチレイドの現在の設定と状態を表示します",
        "Mostra a configuração e o status atual do antiraid",
        "Zeigt aktuelle Antiraid-Einstellungen und Status",
    ),
    "Activa el sistema antiraid en este servidor": (
        "Enable the antiraid system in this server",
        "Active le système antiraid sur ce serveur",
        "在此服务器启用反袭击系统",
        "このサーバーでアンチレイドを有効にします",
        "Ativa o sistema antiraid neste servidor",
        "Aktiviert das Antiraid-System auf diesem Server",
    ),
    "Desactiva el sistema antiraid en este servidor": (
        "Disable the antiraid system in this server",
        "Désactive le système antiraid sur ce serveur",
        "在此服务器禁用反袭击系统",
        "このサーバーでアンチレイドを無効にします",
        "Desativa o sistema antiraid neste servidor",
        "Deaktiviert das Antiraid-System auf diesem Server",
    ),
    "Define la sanción antiraid ante cuentas sospechosas": (
        "Set the antiraid sanction for suspicious accounts",
        "Définit la sanction antiraid contre les comptes suspects",
        "设置对可疑账号的反袭击处罚",
        "不審なアカウントへのアンチレイド処罰を設定します",
        "Define a sanção antiraid para contas suspeitas",
        "Legt die Antiraid-Strafe für verdächtige Konten fest",
    ),
    "Configura la detección de ingresos masivos": (
        "Configure mass-join detection",
        "Configure la détection des arrivées massives",
        "配置批量加入检测规则",
        "大量参加の検出設定を構成します",
        "Configura a detecção de entradas em massa",
        "Konfiguriert die Massenbeitritt-Erkennung",
    ),
    "Configura el filtro de antigüedad mínima de cuentas": (
        "Configure the minimum account age filter",
        "Configure le filtre d'ancienneté minimale des comptes",
        "配置账号最低注册天数过滤器",
        "最小アカウント作成日数フィルターを設定します",
        "Configura o filtro de idade mínima de contas",
        "Konfiguriert den Filter für das Mindestkontoalter",
    ),
    "Activa o desactiva la protección contra cuentas sin avatar": (
        "Toggle protection against accounts without an avatar",
        "Active ou désactive la protection contre les comptes sans avatar",
        "开启或关闭无头像账号拦截保护",
        "アバターなしアカウントの保護を切り替えます",
        "Ativa ou desativa a proteção contra contas sem avatar",
        "Schaltet den Schutz vor Konten ohne Avatar um",
    ),
    "Define o quita el canal de logs del antiraid": (
        "Set or remove the antiraid log channel",
        "Définit ou retire le salon de logs antiraid",
        "设置或移除反袭击日志频道",
        "アンチレイドのログチャンネルを設定または解除します",
        "Define ou remove o canal de logs do antiraid",
        "Setzt oder entfernt den Antiraid-Log-Kanal",
    ),
    "Abre el panel interactivo de configuración del antiraid": (
        "Open the interactive antiraid settings panel",
        "Ouvre le panneau interactif de configuration antiraid",
        "打开交互式反袭击设置面板",
        "対話型アンチレイド設定パネルを開きます",
        "Abre o painel interativo de configuração do antiraid",
        "Öffnet das interaktive Antiraid-Einstellungspanel",
    ),
    "Gestión de lista blanca virtual, roles exentos y confianza": (
        "Manage virtual whitelist, exempt roles, and trusted admins",
        "Gestion de la liste blanche virtuelle, rôles exemptés et confiance",
        "管理虚拟白名单、豁免身份组与受信任管理员",
        "仮想ホワイトリスト・除外ロール・信頼済み管理者管理",
        "Gestão de lista branca virtual, cargos isentos e confiança",
        "Verwaltung von Whitelist, Ausnahmerollen und Vertrauten",
    ),
    "Lista usuarios, roles exentos y trusted en la whitelist": (
        "List whitelisted users, exempt roles, and trusted admins",
        "Liste utilisateurs, rôles exemptés et admins de confiance",
        "列出白名单用户、豁免身份组和受信任管理员",
        "ホワイトリストのユーザー・除外ロール・信頼済みを一覧表示",
        "Lista usuários, cargos isentos e confiáveis na lista branca",
        "Listet Whitelist-Benutzer, Ausnahmerollen und Vertraute auf",
    ),
    "Otorga permisos de lista blanca a un usuario": (
        "Grant whitelist permissions to a user",
        "Accorde des permissions de liste blanche à un utilisateur",
        "向用户授予白名单权限",
        "ユーザーにホワイトリスト権限を付与します",
        "Concede permissões de lista branca a um usuário",
        "Gewährt einem Benutzer Whitelist-Berechtigungen",
    ),
    "Revoca permisos específicos o todos los permisos de un usuario": (
        "Revoke specific or all whitelist permissions from a user",
        "Révoque des permissions spécifiques ou toutes d'un utilisateur",
        "撤销用户的特定或全部白名单权限",
        "ユーザーの指定または全ホワイトリスト権限を剥奪します",
        "Revoga permissões específicas ou todas de um usuário",
        "Entzieht einem Benutzer einzelne oder alle Whitelist-Rechte",
    ),
    "Consulta los permisos de whitelist de un usuario": (
        "View a user's whitelist permissions",
        "Consulte les permissions de liste blanche d'un utilisateur",
        "查看用户的白名单权限",
        "ユーザーのホワイトリスト権限を確認します",
        "Consulta as permissões de lista branca de um usuário",
        "Zeigt die Whitelist-Berechtigungen eines Benutzers",
    ),
    "Muestra el catálogo de permisos y presets de whitelist": (
        "Show the catalog of whitelist permissions and presets",
        "Affiche le catalogue des permissions et préréglages",
        "显示白名单权限目录与预设",
        "ホワイトリスト権限とプリセット一覧を表示します",
        "Mostra o catálogo de permissões e predefinições da lista branca",
        "Zeigt den Katalog der Whitelist-Rechte und Voreinstellungen",
    ),
    "Limpia toda la whitelist del servidor": (
        "Clear the entire server whitelist",
        "Vide toute la liste blanche du serveur",
        "清空整个服务器的白名单",
        "サーバーのホワイトリストをすべてクリアします",
        "Limpa toda a lista branca do servidor",
        "Leert die gesamte Server-Whitelist",
    ),
    "Agrega un rol exento a la whitelist": (
        "Add an exempt role to the whitelist",
        "Ajoute un rôle exempté à la liste blanche",
        "向白名单添加豁免身份组",
        "ホワイトリストに除外ロールを追加します",
        "Adiciona um cargo isento à lista branca",
        "Fügt der Whitelist eine ausgenommene Rolle hinzu",
    ),
    "Quita un rol exento de la whitelist": (
        "Remove an exempt role from the whitelist",
        "Retire un rôle exempté de la liste blanche",
        "从白名单移除豁免身份组",
        "ホワイトリストから除外ロールを削除します",
        "Remove um cargo isento da lista branca",
        "Entfernt eine ausgenommene Rolle aus der Whitelist",
    ),
    "Añade un administrador de confianza (solo dueño)": (
        "Add a trusted administrator (owner only)",
        "Ajoute un administrateur de confiance (propriétaire)",
        "添加受信任管理员（仅所有者）",
        "信頼済み管理者を追加します（所有者のみ）",
        "Adiciona um administrador confiável (somente dono)",
        "Fügt einen vertrauenswürdigen Admin hinzu (nur Besitzer)",
    ),
    "Quita un administrador de confianza (solo dueño)": (
        "Remove a trusted administrator (owner only)",
        "Retire un administrateur de confiance (propriétaire)",
        "移除受信任管理员（仅所有者）",
        "信頼済み管理者を削除します（所有者のみ）",
        "Remove um administrador confiável (somente dono)",
        "Entfernt einen vertrauenswürdigen Admin (nur Besitzer)",
    ),
    "Lista los usuarios de confianza del servidor": (
        "List the server's trusted users",
        "Liste les utilisateurs de confiance du serveur",
        "列出服务器受信任用户",
        "サーバーの信頼済みユーザーを一覧表示します",
        "Lista os usuários confiáveis do servidor",
        "Listet vertrauenswürdige Benutzer des Servers auf",
    ),
    "Filtros de invitaciones, enlaces, palabras y antiscam": (
        "Invite, link, blocked word, and AI anti-scam filters",
        "Filtres d'invitations, liens, mots bloqués et anti-arnaque",
        "邀请链接、外链、敏感词与 AI 反诈骗过滤",
        "招待・リンク・禁止ワード・アンチスキャムフィルター",
        "Filtros de convites, links, palavras e antiscam",
        "Einladungs-, Link-, Wort- und Anti-Scam-Filter",
    ),
    "Muestra la configuración actual de los filtros de contenido": (
        "Show current content filter settings",
        "Affiche la configuration actuelle des filtres de contenu",
        "显示当前内容过滤器设置",
        "現在のコンテンツフィルター設定を表示します",
        "Mostra a configuração atual dos filtros de conteúdo",
        "Zeigt aktuelle Inhaltsfilter-Einstellungen",
    ),
    "Activa o desactiva el bloqueo de invitaciones de Discord": (
        "Toggle blocking of Discord invite links",
        "Active ou désactive le blocage des invitations Discord",
        "开启或关闭 Discord 邀请链接拦截",
        "Discord招待リンクのブロックを切り替えます",
        "Ativa ou desativa o bloqueio de convites do Discord",
        "Schaltet das Blockieren von Discord-Einladungen um",
    ),
    "Activa o desactiva el bloqueo de enlaces externos": (
        "Toggle blocking of external links",
        "Active ou désactive le blocage des liens externes",
        "开启或关闭外部链接拦截",
        "外部リンクのブロックを切り替えます",
        "Ativa ou desativa o bloqueio de links externos",
        "Schaltet das Blockieren externer Links um",
    ),
    "Administra los dominios permitidos cuando anti-enlaces está activo": (
        "Manage allowed domains when anti-links is enabled",
        "Gère les domaines autorisés quand l'anti-liens est actif",
        "管理开启反外链时允许的域名列表",
        "アンチリンク有効時の許可ドメインを管理します",
        "Gerencia domínios permitidos com anti-links ativo",
        "Verwaltet erlaubte Domains bei aktivem Anti-Link-Filter",
    ),
    "Administra la lista de palabras bloqueadas": (
        "Manage the list of blocked words",
        "Gère la liste des mots bloqués",
        "管理屏蔽词列表",
        "禁止ワードリストを管理します",
        "Gerencia a lista de palavras bloqueadas",
        "Verwaltet die Liste blockierter Wörter",
    ),
    "Activa o desactiva el modo solo imágenes en un canal": (
        "Toggle image-only mode for a channel",
        "Active ou désactive le mode images uniquement dans un salon",
        "开启或关闭频道的仅图片模式",
        "チャンネルの画像専用モードを切り替えます",
        "Ativa ou desativa o modo somente imagens em um canal",
        "Schaltet den Nur-Bilder-Modus für einen Kanal um",
    ),
    "Configura el filtro antiscam y antiphishing con IA": (
        "Configure the AI anti-scam and anti-phishing filter",
        "Configure le filtre anti-arnaque et anti-phishing par IA",
        "配置 AI 反诈骗与反钓鱼过滤器",
        "AIアンチスキャム・フィッシング対策フィルターを設定します",
        "Configura o filtro antiscam e antiphishing com IA",
        "Konfiguriert den KI-Anti-Scam- und Anti-Phishing-Filter",
    ),
    "Gestiona canales y roles exentos de los filtros": (
        "Manage channels and roles exempt from filters",
        "Gère les salons et rôles exemptés des filtres",
        "管理豁免过滤的频道与身份组",
        "フィルター対象外のチャンネル・ロールを管理します",
        "Gerencia canais e cargos isentos dos filtros",
        "Verwaltet von Filtern ausgenommene Kanäle und Rollen",
    ),
    "Define o desactiva el canal de logs de filtros": (
        "Set or disable the content filter log channel",
        "Définit ou désactive le salon de logs des filtres",
        "设置或禁用过滤器日志频道",
        "フィルターのログチャンネルを設定または無効にします",
        "Define ou desativa o canal de logs de filtros",
        "Setzt oder deaktiviert den Filter-Log-Kanal",
    ),
    "Snapshots estructurales y reconstrucción del servidor": (
        "Server structure snapshots and recovery rebuilds",
        "Snapshots structurels et reconstruction du serveur",
        "服务器架构快照与一键重建",
        "サーバー構造スナップショットと再構築",
        "Snapshots estruturais e reconstrução do servidor",
        "Struktur-Snapshots und Wiederaufbau des Servers",
    ),
    "Muestra el detalle del snapshot activo o indicado": (
        "Show details of the active or specified snapshot",
        "Affiche les détails du snapshot actif ou indiqué",
        "显示当前激活或指定快照的详情",
        "有効または指定したスナップショットの詳細を表示します",
        "Mostra detalhes do snapshot ativo ou informado",
        "Zeigt Details des aktiven oder angegebenen Snapshots",
    ),
    "Guarda un nuevo snapshot estructural del servidor": (
        "Save a new structural snapshot of the server",
        "Enregistre un nouveau snapshot structurel du serveur",
        "保存新的服务器结构快照",
        "サーバーの新しい構造スナップショットを保存します",
        "Salva um novo snapshot estrutural do servidor",
        "Speichert einen neuen Struktur-Snapshot des Servers",
    ),
    "Actualiza el snapshot activo o indicado con el estado actual": (
        "Update the active or specified snapshot with current state",
        "Met à jour le snapshot actif ou indiqué avec l'état actuel",
        "用当前状态更新激活或指定的快照",
        "現在の状態でスナップショットを更新します",
        "Atualiza o snapshot ativo ou informado com o estado atual",
        "Aktualisiert den Snapshot mit dem aktuellen Serverzustand",
    ),
    "Lista todos los snapshots guardados en este servidor": (
        "List all snapshots saved for this server",
        "Liste tous les snapshots enregistrés sur ce serveur",
        "列出此服务器保存的所有快照",
        "このサーバーの全スナップショットを一覧表示します",
        "Lista todos os snapshots salvos neste servidor",
        "Listet alle gespeicherten Snapshots dieses Servers auf",
    ),
    "Marca un snapshot como activo para reconstrucciones": (
        "Mark a snapshot as active for rebuilds",
        "Définit un snapshot comme actif pour les reconstructions",
        "将某个快照设为重建时的激活快照",
        "再構築用に使用するアクティブスナップショットを設定します",
        "Define um snapshot como ativo para reconstruções",
        "Markiert einen Snapshot als aktiv für Wiederaufbauten",
    ),
    "Elimina un snapshot guardado por nombre": (
        "Delete a saved snapshot by name",
        "Supprime un snapshot enregistré par nom",
        "按名称删除已保存的快照",
        "名前を指定してスナップショットを削除します",
        "Exclui um snapshot salvo pelo nome",
        "Löscht einen gespeicherten Snapshot anhand des Namens",
    ),
    "Elimina snapshots antiguos conservando los más recientes": (
        "Prune old snapshots while keeping the newest ones",
        "Supprime les anciens snapshots en gardant les plus récents",
        "清理旧快照并保留最新的快照",
        "新しいものを残して古いスナップショットを削除します",
        "Remove snapshots antigos mantendo os mais recentes",
        "Entfernt alte Snapshots und behält die neuesten",
    ),
    "Elimina todos los snapshots estructurales del servidor": (
        "Delete all structural snapshots for this server",
        "Supprime tous les snapshots structurels du serveur",
        "删除此服务器的所有结构快照",
        "このサーバーの全スナップショットを削除します",
        "Exclui todos os snapshots estruturais do servidor",
        "Löscht alle Struktur-Snapshots dieses Servers",
    ),
    "Reconstruye roles y canales desde un snapshot guardado": (
        "Rebuild roles and channels from a saved snapshot",
        "Reconstruit rôles et salons depuis un snapshot enregistré",
        "从已保存的快照重建身份组与频道",
        "保存されたスナップショットからロールとチャンネルを再構築",
        "Reconstrói cargos e canais a partir de um snapshot salvo",
        "Stellt Rollen und Kanäle aus einem Snapshot wieder her",
    ),
    "Sistema de verificación persistente por botón o captcha": (
        "Persistent button or captcha verification system",
        "Système de vérification persistant par bouton ou captcha",
        "持久化按钮或验证码验证系统",
        "ボタンまたはキャプチャによる永続認証システム",
        "Sistema de verificação persistente por botão ou captcha",
        "Dauerhaftes Verifizierungssystem per Button oder Captcha",
    ),
    "Configura el sistema de verificación del servidor": (
        "Configure the server's verification system",
        "Configure le système de vérification du serveur",
        "配置服务器验证系统",
        "サーバーの認証システムを設定します",
        "Configura o sistema de verificação do servidor",
        "Konfiguriert das Server-Verifizierungssystem",
    ),
    "Publica el panel interactivo de verificación en un canal": (
        "Post the interactive verification panel in a channel",
        "Publie le panneau interactif de vérification dans un salon",
        "在频道中发布交互式验证面板",
        "チャンネルに対話型認証パネルを投稿します",
        "Publica o painel interativo de verificação em um canal",
        "Veröffentlicht das interaktive Verifizierungspanel im Kanal",
    ),
    "Muestra el estado actual del sistema de verificación": (
        "Show current verification system status",
        "Affiche l'état actuel du système de vérification",
        "显示当前验证系统状态",
        "認証システムの現在の状態を表示します",
        "Mostra o status atual do sistema de verificação",
        "Zeigt den aktuellen Status des Verifizierungssystems",
    ),
    "Desactiva temporalmente la verificación sin borrar su configuración": (
        "Temporarily disable verification without erasing settings",
        "Désactive temporairement la vérification sans supprimer la config",
        "暂时禁用验证而不删除配置",
        "設定を消さずに認証を一時無効化します",
        "Desativa temporariamente a verificação sem apagar a configuração",
        "Deaktiviert die Verifizierung vorübergehend ohne Konfigverlust",
    ),
    "Elimina por completo la configuración de verificación": (
        "Completely remove the verification configuration",
        "Supprime complètement la configuration de vérification",
        "彻底删除验证系统配置",
        "認証システムの設定を完全に削除します",
        "Remove completamente a configuração de verificação",
        "Entfernt die Verifizierungskonfiguration vollständig",
    ),
    "Respuestas automáticas personalizadas por disparador": (
        "Custom trigger-based automatic responses",
        "Réponses automatiques personnalisées par déclencheur",
        "基于触发词的自定义自动回复",
        "トリガーに応じたカスタム自動応答",
        "Respostas automáticas personalizadas por gatilho",
        "Benutzerdefinierte automatische Antworten per Auslöser",
    ),
    "Crea una nueva respuesta automática": (
        "Create a new auto-response",
        "Crée une nouvelle réponse automatique",
        "创建新的自动回复",
        "新しい自動応答を作成します",
        "Cria uma nova resposta automática",
        "Erstellt eine neue automatische Antwort",
    ),
    "Elimina una respuesta automática existente": (
        "Delete an existing auto-response",
        "Supprime une réponse automatique existante",
        "删除已有自动回复",
        "既存の自動応答を削除します",
        "Remove uma resposta automática existente",
        "Löscht eine vorhandene automatische Antwort",
    ),
    "Actualiza el texto de respuesta de un disparador": (
        "Update a trigger's response text",
        "Met à jour le texte de réponse d'un déclencheur",
        "更新触发词的回复文本",
        "トリガーの応答テキストを更新します",
        "Atualiza o texto de resposta de um gatilho",
        "Aktualisiert den Antworttext eines Auslösers",
    ),
    "Lista todas las respuestas automáticas del servidor": (
        "List all server auto-responses",
        "Liste toutes les réponses automatiques du serveur",
        "列出服务器的所有自动回复",
        "サーバーの全自動応答を一覧表示します",
        "Lista todas as respostas automáticas do servidor",
        "Listet alle automatischen Antworten des Servers auf",
    ),
    "Muestra detalles de una respuesta automática": (
        "Show details of an auto-response",
        "Affiche les détails d'une réponse automatique",
        "显示某条自动回复的详情",
        "自動応答の詳細を表示します",
        "Mostra detalhes de uma resposta automática",
        "Zeigt Details einer automatischen Antwort",
    ),
    "Activa o desactiva un disparador sin eliminarlo": (
        "Enable or disable a trigger without deleting it",
        "Active ou désactive un déclencheur sans le supprimer",
        "启用或禁用触发词而不删除",
        "削除せずにトリガーを有効/無効にします",
        "Ativa ou desativa um gatilho sem excluí-lo",
        "Aktiviert oder deaktiviert einen Auslöser ohne Löschen",
    ),
    "Cambia el tipo de coincidencia de un disparador": (
        "Change a trigger's match mode",
        "Change le mode de correspondance d'un déclencheur",
        "更改触发词的匹配模式",
        "トリガーの一致方式を変更します",
        "Altera o tipo de correspondência de um gatilho",
        "Ändert den Übereinstimmungstyp eines Auslösers",
    ),
    "Elimina todas las respuestas automáticas del servidor": (
        "Delete all server auto-responses",
        "Supprime toutes les réponses automatiques du serveur",
        "删除服务器所有自动回复",
        "サーバーの全自動応答を削除します",
        "Exclui todas as respostas automáticas do servidor",
        "Löscht alle automatischen Antworten des Servers",
    ),
    "Asignación automática de roles al ingresar al servidor": (
        "Automatic role assignment when joining the server",
        "Attribution automatique de rôles à l'arrivée sur le serveur",
        "成员加入服务器时自动分配身份组",
        "サーバー参加時の自動ロール付与",
        "Atribuição automática de cargos ao entrar no servidor",
        "Automatische Rollenzuweisung beim Serverbeitritt",
    ),
    "Añade un rol para asignar automáticamente al entrar": (
        "Add a role to auto-assign on join",
        "Ajoute un rôle à attribuer automatiquement à l'arrivée",
        "添加加入时自动分配的身份组",
        "参加時に自動付与するロールを追加します",
        "Adiciona um cargo para atribuir automaticamente ao entrar",
        "Fügt eine beim Beitritt automatisch zuzuweisende Rolle hinzu",
    ),
    "Elimina un rol de la lista de asignación automática": (
        "Remove a role from auto-assign list",
        "Retire un rôle de la liste d'attribution automatique",
        "从自动分配列表中移除身份组",
        "自動付与リストからロールを削除します",
        "Remove um cargo da lista de atribuição automática",
        "Entfernt eine Rolle aus der Auto-Zuweisungsliste",
    ),
    "Muestra los roles automáticos configurados": (
        "Show configured auto-roles",
        "Affiche les rôles automatiques configurés",
        "显示已配置的自动身份组",
        "設定済みの自動ロールを表示します",
        "Mostra os cargos automáticos configurados",
        "Zeigt konfigurierte Auto-Rollen an",
    ),
    "Limpia los roles automáticos de una categoría o todos": (
        "Clear auto-roles for a category or all",
        "Vide les rôles automatiques d'une catégorie ou tous",
        "清空某类别或全部自动身份组",
        "指定カテゴリまたはすべての自動ロールをクリアします",
        "Limpa os cargos automáticos de uma categoria ou todos",
        "Löscht Auto-Rollen einer Kategorie oder alle",
    ),
    "Permisos virtuales de Null con precedencia de denegación": (
        "Null virtual permissions with deny precedence",
        "Permissions virtuelles Null avec priorité au refus",
        "带拒绝优先级的 Null 虚拟权限",
        "拒否優先のNull仮想権限システム",
        "Permissões virtuais do Null com precedência de negação",
        "Virtuelle Null-Berechtigungen mit Ablehnungsvorrang",
    ),
    "Concede un permiso virtual a un usuario o rol": (
        "Grant a virtual permission to a user or role",
        "Accorde une permission virtuelle à un utilisateur ou rôle",
        "向用户或身份组授予虚拟权限",
        "ユーザーまたはロールに仮想権限を付与します",
        "Concede uma permissão virtual a um usuário ou cargo",
        "Gewährt einem Benutzer oder einer Rolle eine virtuelle Berechtigung",
    ),
    "Deniega explícitamente un permiso virtual a un usuario o rol": (
        "Explicitly deny a virtual permission to a user or role",
        "Refuse explicitement une permission virtuelle",
        "明确拒绝用户或身份组的某项虚拟权限",
        "ユーザーまたはロールの仮想権限を明示的に拒否します",
        "Nega explicitamente uma permissão virtual a um usuário ou cargo",
        "Verweigert einem Benutzer oder einer Rolle explizit eine Berechtigung",
    ),
    "Elimina una regla de permiso virtual de un usuario o rol": (
        "Remove a virtual permission rule from a user or role",
        "Supprime une règle de permission virtuelle",
        "移除用户或身份组的一条虚拟权限规则",
        "ユーザーまたはロールの仮想権限ルールを削除します",
        "Remove uma regra de permissão virtual de um usuário ou cargo",
        "Entfernt eine virtuelle Berechtigungsregel",
    ),
    "Elimina todas las reglas de permisos virtuales de un objetivo": (
        "Clear all virtual permission rules for a target",
        "Supprime toutes les règles de permissions d'une cible",
        "清除目标的所有虚拟权限规则",
        "対象の全仮想権限ルールを削除します",
        "Remove todas as regras de permissões virtuais de um alvo",
        "Löscht alle virtuellen Berechtigungsregeln eines Ziels",
    ),
    "Elimina todas las reglas de permisos virtuales del servidor": (
        "Clear all virtual permission rules in the server",
        "Supprime toutes les règles de permissions du serveur",
        "清除服务器的所有虚拟权限规则",
        "サーバーの全仮想権限ルールを削除します",
        "Remove todas as regras de permissões virtuais do servidor",
        "Löscht alle virtuellen Berechtigungsregeln des Servers",
    ),
    "Muestra los permisos virtuales efectivos de un miembro": (
        "Show a member's effective virtual permissions",
        "Affiche les permissions virtuelles effectives d'un membre",
        "显示成员当前生效的虚拟权限",
        "メンバーの有効な仮想権限を表示します",
        "Mostra as permissões virtuais efetivas de um membro",
        "Zeigt effektive virtuelle Berechtigungen eines Mitglieds",
    ),
    "Lista todas las reglas de permisos virtuales del servidor": (
        "List all virtual permission rules in the server",
        "Liste toutes les règles de permissions du serveur",
        "列出服务器的所有虚拟权限规则",
        "サーバーの全仮想権限ルールを一覧表示します",
        "Lista todas as regras de permissões virtuais do servidor",
        "Listet alle virtuellen Berechtigungsregeln des Servers auf",
    ),
    "Muestra el catálogo completo de permisos virtuales de Null": (
        "Show the full catalog of Null virtual permissions",
        "Affiche le catalogue complet des permissions virtuelles",
        "显示 Null 虚拟权限完整目录",
        "Null仮想権限の完全カタログを表示します",
        "Mostra o catálogo completo de permissões virtuais do Null",
        "Zeigt den vollständigen Katalog virtueller Null-Rechte",
    ),
    "Gestión segura de roles respetando la jerarquía del servidor": (
        "Safe role management respecting server role hierarchy",
        "Gestion sécurisée des rôles respectant la hiérarchie",
        "遵循服务器层级的安全身份组管理",
        "サーバー階層を尊重した安全なロール管理",
        "Gestão segura de cargos respeitando a hierarquia",
        "Sichere Rollenverwaltung unter Beachtung der Hierarchie",
    ),
    "Asigna un rol a un miembro respetando la jerarquía": (
        "Assign a role to a member respecting hierarchy",
        "Attribue un rôle à un membre en respectant la hiérarchie",
        "遵循层级向成员分配身份组",
        "階層を尊重してメンバーにロールを付与します",
        "Atribui um cargo a um membro respeitando a hierarquia",
        "Weist einem Mitglied eine Rolle gemäß Hierarchie zu",
    ),
    "Retira un rol de un miembro respetando la jerarquía": (
        "Remove a role from a member respecting hierarchy",
        "Retire un rôle à un membre en respectant la hiérarchie",
        "遵循层级移除成员的身份组",
        "階層を尊重してメンバーからロールを剥奪します",
        "Remove um cargo de um membro respeitando a hierarquia",
        "Entfernt eine Rolle von einem Mitglied gemäß Hierarchie",
    ),
    "Crea un nuevo rol en el servidor": (
        "Create a new role in the server",
        "Crée un nouveau rôle sur le serveur",
        "在服务器中创建新身份组",
        "サーバーに新しいロールを作成します",
        "Cria um novo cargo no servidor",
        "Erstellt eine neue Rolle auf dem Server",
    ),
    "Elimina un rol del servidor respetando la jerarquía": (
        "Delete a server role respecting hierarchy",
        "Supprime un rôle du serveur en respectant la hiérarchie",
        "遵循层级删除服务器身份组",
        "階層を尊重してサーバーロールを削除します",
        "Exclui um cargo do servidor respeitando a hierarquia",
        "Löscht eine Serverrolle gemäß Hierarchie",
    ),
    "Asigna o retira un rol a todos los miembros del servidor": (
        "Add or remove a role for all server members",
        "Attribue ou retire un rôle à tous les membres du serveur",
        "为服务器全体成员添加或移除身份组",
        "サーバー全メンバーにロールを一括付与または剥奪します",
        "Adiciona ou remove um cargo de todos os membros",
        "Weist allen Servermitgliedern eine Rolle zu oder entfernt sie",
    ),
    "Asigna o retira un rol a todos los miembros humanos": (
        "Add or remove a role for all human members",
        "Attribue ou retire un rôle à tous les membres humains",
        "为所有人类成员添加或移除身份组",
        "すべての人間メンバーにロールを一括付与または剥奪します",
        "Adiciona ou remove um cargo de todos os humanos",
        "Weist allen menschlichen Mitgliedern eine Rolle zu oder entfernt sie",
    ),
    "Asigna o retira un rol a todos los bots del servidor": (
        "Add or remove a role for all bots in the server",
        "Attribue ou retire un rôle à tous les bots du serveur",
        "为服务器所有机器人添加或移除身份组",
        "サーバー内の全Botにロールを一括付与または剥奪します",
        "Adiciona ou remove um cargo de todos os bots",
        "Weist allen Bots auf dem Server eine Rolle zu oder entfernt sie",
    ),
}

# Fusión opcional con diccionarios extendidos (7 idiomas) para todos los módulos y locales slash.
for _ext_mod_name, _cmd_attr, _exact_attr, _bold_attr, _title_attr, _regex_attr in (
    (
        "i18n_ext_core",
        "EXTRA_COMMAND_DESCRIPTIONS",
        "EXTRA_EXACT_CORE",
        "EXTRA_BOLD_LABELS_CORE",
        "EXTRA_TITLE_PREFIXES_CORE",
        "EXTRA_REGEX_CORE",
    ),
    (
        "i18n_ext_security",
        None,
        "EXTRA_EXACT_SECURITY",
        "EXTRA_BOLD_LABELS_SECURITY",
        "EXTRA_TITLE_PREFIXES_SECURITY",
        "EXTRA_REGEX_SECURITY",
    ),
    (
        "i18n_ext_ranking_rp",
        None,
        "EXTRA_EXACT_RANKING_RP",
        "EXTRA_BOLD_LABELS_RANKING_RP",
        "EXTRA_TITLE_PREFIXES_RANKING_RP",
        "EXTRA_REGEX_RANKING_RP",
    ),
    (
        "i18n_ext_comm_media",
        None,
        "EXTRA_EXACT_COMM_MEDIA",
        "EXTRA_BOLD_LABELS_COMM_MEDIA",
        "EXTRA_TITLE_PREFIXES_COMM_MEDIA",
        "EXTRA_REGEX_COMM_MEDIA",
    ),
):
    try:
        _ext_mod = __import__(f"{__package__}.{_ext_mod_name}", fromlist=["*"])
    except ImportError:
        continue
    if _cmd_attr and hasattr(_ext_mod, _cmd_attr):
        for _k, _v in getattr(_ext_mod, _cmd_attr).items():
            _COMMAND_DESCRIPTIONS.setdefault(_k, _v)
    if hasattr(_ext_mod, _exact_attr):
        for _k, _v in getattr(_ext_mod, _exact_attr).items():
            _EXACT_UI.setdefault(_k, _v)
    if hasattr(_ext_mod, _bold_attr):
        for _k, _v in getattr(_ext_mod, _bold_attr).items():
            _BOLD_LABELS.setdefault(_k, _v)
    if hasattr(_ext_mod, _title_attr):
        for _k, _v in getattr(_ext_mod, _title_attr).items():
            _TITLE_PREFIXES.setdefault(_k, _v)
    if hasattr(_ext_mod, _regex_attr):
        _REGEX_PATTERNS = (*_REGEX_PATTERNS, *getattr(_ext_mod, _regex_attr))

# Precompilación de expresiones regulares para etiquetas en negrita (`**Etiqueta:**` o `**Etiqueta**:`).
_BOLD_LABEL_RE = re.compile(
    r"\*\*("
    + "|".join(re.escape(k) for k in sorted(_BOLD_LABELS.keys(), key=len, reverse=True))
    + r")(\*\*:|:\*\*)"
)

_TITLE_SEP_RE = re.compile(r"^(.+?)( · | — )(.+)$")
_MD_LINK_RE = re.compile(rf"\[([^\[\]\n]+)\]\(({_TOK_OPEN}\d+{_TOK_CLOSE})\)")
_MORE_COUNT_RE = re.compile(r"(…\s*)?\(\+(\d+)\s+más\)")
_MORE_COUNT_TMPL: TransTuple = (
    r"\1(+\2 more)",
    r"\1(+\2 de plus)",
    r"\1(还有 \2 项)",
    r"\1(他\2件)",
    r"\1(+\2 mais)",
    r"\1(+\2 weitere)",
)
_BOLD_STANDALONE_RE = re.compile(r"\*\*([^\*\n]{2,60})\*\*")
_PLAIN_KV_RE = re.compile(r"^([^:\n]{2,44}):\s+(.+)$")
_PAREN_TAG_RE = re.compile(r"\(([^()\n]{2,48})\)")
_ORIGINAL_LABEL: TransTuple = ("Original", "Original", "原文", "原文", "Original", "Original")


def normalize_lang(lang: Any) -> str:
    """Normaliza cualquier identificador de idioma (`en-US`, `pt-BR`, `zh-CN`, etc.) a los 7 códigos."""
    raw = str(lang or "es").strip().lower()
    if not raw:
        return "es"
    code = raw[:2]
    return code if code in SUPPORTED_LANGS else "es"


def _clip(text: str, limit: int) -> str:
    """Recorta `text` respetando el límite oficial de Discord."""
    if len(text) <= limit:
        return text
    if limit <= 1:
        return text[:limit]
    return text[: limit - 1].rstrip() + "…"


def _protect_tokens(text: str) -> tuple[str, list[str]]:
    """Sustituye tokens de Discord, código y URLs por marcadores seguros."""
    tokens: list[str] = []

    def _repl(match: re.Match[str]) -> str:
        idx = len(tokens)
        tokens.append(match.group(0))
        return f"{_TOK_OPEN}{idx}{_TOK_CLOSE}"

    return _PROTECT_TOKEN_RE.sub(_repl, text), tokens


def _restore_tokens(text: str, tokens: list[str]) -> str:
    """Restaura intactos los tokens protegidos."""
    if not tokens:
        return text
    return _RESTORE_TOKEN_RE.sub(lambda m: tokens[int(m.group(1))], text)


def _lookup_exact(text: str, lang_idx: int) -> str | None:
    hit = _EXACT_UI.get(text)
    if hit is not None:
        return hit[lang_idx]
    hit_cmd = _COMMAND_DESCRIPTIONS.get(text)
    if hit_cmd is not None:
        return hit_cmd[lang_idx]
    return None


def _translate_md_links(text: str, lang_idx: int) -> str:
    if "[" not in text or _TOK_OPEN not in text:
        return text

    def _repl(match: re.Match[str]) -> str:
        lbl = match.group(1)
        tok = match.group(2)
        tr = _lookup_exact(lbl, lang_idx) or _apply_regex_patterns(lbl, lang_idx)
        return f"[{tr}]({tok})" if tr is not None else match.group(0)

    return _MD_LINK_RE.sub(_repl, text)


def _translate_parens(text: str, lang_idx: int) -> str:
    if "(" not in text:
        return text
    out = _MORE_COUNT_RE.sub(
        lambda m: f"{m.group(1) or ''}{_MORE_COUNT_TMPL[lang_idx].replace(chr(92) + '1', '').replace(chr(92) + '2', m.group(2))}",
        text,
    )

    def _repl_tag(match: re.Match[str]) -> str:
        inner = match.group(1)
        tr = _lookup_exact(inner, lang_idx) or _apply_regex_patterns(inner, lang_idx)
        return f"({tr})" if tr is not None else match.group(0)

    return _PAREN_TAG_RE.sub(_repl_tag, out)


def _translate_bold_values(text: str, lang_idx: int) -> str:
    if "**" not in text:
        return text

    def _repl(match: re.Match[str]) -> str:
        inner = match.group(1)
        if inner.endswith(":"):
            return match.group(0)
        tr = _lookup_exact(inner, lang_idx)
        return f"**{tr}**" if tr is not None else match.group(0)

    return _BOLD_STANDALONE_RE.sub(_repl, text)


def _translate_bold_labels(line: str, lang_idx: int) -> str:
    def _repl(match: re.Match[str]) -> str:
        label = match.group(1)
        closing = match.group(2)
        translated = _BOLD_LABELS[label][lang_idx]
        return f"**{translated}{closing}"

    out = _BOLD_LABEL_RE.sub(_repl, line)
    # Traduce valores exactos comunes tras una etiqueta en negrita (ej. `**Estado:** Activado`).
    if out != line:
        m_val = re.search(r"((?:\*\*:|:\*\*)\s*)([^\n·|]+)$", out)
        if m_val is not None:
            raw_val = m_val.group(2).strip()
            tr_val = _lookup_exact(raw_val, lang_idx) or _apply_regex_patterns(raw_val, lang_idx)
            if tr_val is not None and tr_val != raw_val:
                out = out[: m_val.start(2)] + tr_val
            else:
                out = re.sub(
                    r"((?:\*\*:|:\*\*)\s*)(Sí|No|Activado|Desactivado|Activada|Desactivada|Activo|Inactivo|Ninguno|Ninguna|Sin motivo|Ausente|Canal de auditoría|Servidor|Global|Desconocido|Baja|Media|Alta|Máxima|Requerido|Miembros sin rol|Todos los miembros)(\s*(?:\(|$))",
                    lambda m: f"{m.group(1)}{_EXACT_UI[m.group(2)][lang_idx]}{m.group(3)}",
                    out,
                )
    return out


def _translate_comma_list(body: str, lang_idx: int) -> str | None:
    if ", " not in body:
        return None
    # Separa sufijo opcional `… (+N más)` o ` (+N más)` al final
    tail_suffix = ""
    core = body
    m_tail = re.search(r"(\s*…?\s*\(\+\d+\s+más\))$", core)
    if m_tail is not None:
        tail_suffix = _translate_parens(m_tail.group(1), lang_idx)
        core = core[: m_tail.start(1)]
    items = core.split(", ")
    if len(items) < 2:
        return None
    changed = bool(tail_suffix)
    new_items: list[str] = []
    for item in items:
        stripped = item.strip()
        tr = _lookup_exact(stripped, lang_idx) or _apply_regex_patterns(stripped, lang_idx)
        if tr is not None and tr != stripped:
            new_items.append(tr)
            changed = True
        else:
            new_items.append(item)
    if not changed:
        return None
    return ", ".join(new_items) + tail_suffix


def _translate_segment(seg: str, lang_idx: int) -> str:
    if not seg or _ONLY_TOKENS_OR_PUNCT_RE.match(seg):
        return seg
    exact = _lookup_exact(seg, lang_idx)
    if exact is not None:
        return exact
    reg = _apply_regex_patterns(seg, lang_idx)
    if reg is not None:
        return reg
    out = _translate_bold_labels(seg, lang_idx)
    out = _translate_bold_values(out, lang_idx)
    out = _translate_md_links(out, lang_idx)
    out = _translate_parens(out, lang_idx)
    # Plain `Clave: Valor` (si no llevaba negrita y la clave es una etiqueta conocida)
    if out == seg or "**" not in out:
        m_kv = _PLAIN_KV_RE.match(out)
        if m_kv is not None:
            k_raw, v_raw = m_kv.group(1).strip(), m_kv.group(2).strip()
            tr_k = _EXACT_UI.get(k_raw) or _BOLD_LABELS.get(k_raw)
            if tr_k is not None:
                tr_v = (
                    _lookup_exact(v_raw, lang_idx)
                    or _apply_regex_patterns(v_raw, lang_idx)
                    or _translate_comma_list(v_raw, lang_idx)
                    or _translate_bold_values(_translate_parens(v_raw, lang_idx), lang_idx)
                )
                return f"{tr_k[lang_idx]}: {tr_v}"
    return out


def _apply_regex_patterns(text: str, lang_idx: int) -> str | None:
    for pattern, templates in _REGEX_PATTERNS:
        m = pattern.match(text)
        if m is not None:
            result = m.expand(templates[lang_idx])
            # Caso especial: palabras capturadas que también requieren traducción.
            if pattern.pattern.startswith(r"^(Mensaje|Servidor|Canal|Rol|Usuario) ID:"):
                key_word = m.group(1)
                tr_word = _EXACT_UI.get(key_word) or _BOLD_LABELS.get(key_word)
                if tr_word is not None:
                    result = result.replace(key_word, tr_word[lang_idx], 1)
            elif pattern.pattern.startswith(r"^(Mencionable|Separado|Gestionado):"):
                k_word, v_word = m.group(1), m.group(2)
                tr_k = _EXACT_UI.get(k_word)
                tr_v = _EXACT_UI.get(v_word)
                if tr_k is not None:
                    result = result.replace(k_word, tr_k[lang_idx], 1)
                if tr_v is not None:
                    result = result.replace(f"**{v_word}**", f"**{tr_v[lang_idx]}**", 1)
            return result
    return None


def _translate_masked_line(line: str, lang_idx: int) -> str:
    if not line or _ONLY_TOKENS_OR_PUNCT_RE.match(line):
        return line

    # Comprueba primero patrones de línea completa (cubre líneas que empiezan con un token, ej. `<@123> no tiene...`).
    exact_full = _lookup_exact(line, lang_idx)
    if exact_full is not None:
        return exact_full

    regex_full = _apply_regex_patterns(line, lang_idx)
    if regex_full is not None:
        return regex_full

    # Conserva prefijos de viñeta / emoji personalizado / icono antes del contenido real.
    prefix = ""
    body = line
    m_pref = _LEADING_PREFIX_RE.match(line)
    if m_pref is not None:
        prefix, body = m_pref.group(1), m_pref.group(2)
        if not body:
            return line

    exact = _lookup_exact(body, lang_idx)
    if exact is not None:
        return f"{prefix}{exact}"

    regex_hit = _apply_regex_patterns(body, lang_idx)
    if regex_hit is not None:
        return f"{prefix}{regex_hit}"

    # Títulos compuestos `Prefijo · Resto` o `Prefijo — Resto`
    m_sep = _TITLE_SEP_RE.match(body)
    if m_sep is not None:
        left, sep, right = m_sep.group(1), m_sep.group(2), m_sep.group(3)
        tr_left = _TITLE_PREFIXES.get(left)
        if tr_left is not None:
            tr_right = (
                _lookup_exact(right, lang_idx)
                or _apply_regex_patterns(right, lang_idx)
                or _translate_segment(right, lang_idx)
            )
            return f"{prefix}{tr_left[lang_idx]}{sep}{tr_right}"

    # Segmentos separados por ` · ` (footers, filas de metadatos y listas de enlaces)
    if " · " in body:
        parts = body.split(" · ")
        new_parts = [_translate_segment(part, lang_idx) for part in parts]
        joined = " · ".join(new_parts)
        if joined != body:
            return f"{prefix}{joined}"

    # Segmentos separados por ` | ` (resúmenes de estado, logs, rankings)
    if " | " in body:
        parts = body.split(" | ")
        new_parts = [_translate_segment(part, lang_idx) for part in parts]
        joined = " | ".join(new_parts)
        if joined != body:
            return f"{prefix}{joined}"

    # Listas separadas por coma (ej. características destacadas de `/serverinfo` o permisos de `/roleinfo`)
    comma_out = _translate_comma_list(body, lang_idx)
    if comma_out is not None:
        return f"{prefix}{comma_out}"

    # Traducción de segmento único (negritas, enlaces Markdown, paréntesis, `Clave: Valor`)
    seg_out = _translate_segment(body, lang_idx)
    if seg_out != body:
        return f"{prefix}{seg_out}"

    return line


def translate_ui_text(lang: str, text: str) -> str:
    """Traduce un texto de interfaz desde español al idioma `lang` protegiendo tokens Discord.

    Cuando `lang == "es"` o `text` está vacío devuelve `text` inmediatamente sin coste.
    """
    code = normalize_lang(lang)
    if code == "es" or not text or not isinstance(text, str):
        return text

    lang_idx = _LANG_INDEX[code]

    # Paso 0: coincidencia exacta completa (preservando espacios iniciales/finales).
    stripped = text.strip()
    exact_raw = _lookup_exact(stripped, lang_idx)
    if exact_raw is not None:
        if stripped == text:
            return exact_raw
        lead = text[: len(text) - len(text.lstrip())]
        trail = text[len(text.rstrip()) :]
        return f"{lead}{exact_raw}{trail}"

    # Paso 1: proteger tokens Discord, bloques/inline code y URLs.
    masked, tokens = _protect_tokens(text)
    if _ONLY_TOKENS_OR_PUNCT_RE.match(masked):
        return text

    # Paso 2: coincidencia exacta tras enmascarar.
    exact_masked = _lookup_exact(masked.strip(), lang_idx)
    if exact_masked is not None:
        return _restore_tokens(exact_masked, tokens)

    # Paso 3: traducción línea por línea preservando saltos de línea y formato.
    lines = masked.split("\n")
    translated_lines = [_translate_masked_line(ln, lang_idx) for ln in lines]
    result = "\n".join(translated_lines)

    # Paso 4: restaurar tokens protegidos exactamente como estaban.
    return _restore_tokens(result, tokens)


def _is_translate_result_embed(embed: discord.Embed) -> bool:
    title = embed.title or ""
    for prefixes in _TRANSLATE_TITLE_PREFIXES.values():
        if any(title.startswith(p) for p in prefixes):
            return True
    return False


def _is_transcribe_result_embed(embed: discord.Embed) -> bool:
    title = embed.title or ""
    for base in _TRANSCRIBE_TITLES.values():
        if title == base or title.startswith(f"{base} · "):
            return True
    return False


def _localize_translate_embed(code: str, embed: discord.Embed) -> discord.Embed:
    """Localiza solo la interfaz de `/translate` sin re-traducir el texto del usuario."""
    lang_idx = _LANG_INDEX[code]
    title = embed.title or ""
    es_prefix = _TRANSLATE_TITLE_PREFIXES["es"][0]
    target_prefix = _TRANSLATE_TITLE_PREFIXES[code][0]
    if title.startswith(es_prefix):
        embed.title = _clip(target_prefix + title[len(es_prefix) :], _LIMIT_EMBED_TITLE)

    if embed.description:
        lines = embed.description.split("\n")
        if lines:
            m_orig = _ORIGINAL_HEADER_RE.match(lines[0])
            if m_orig is not None:
                lines[0] = f"**{_ORIGINAL_LABEL[lang_idx]} ({m_orig.group(1)})**"
        # Traduce solo el aviso final de archivo adjunto si existe.
        if lines and "Traducción completa adjunta en **traduccion.txt**." in lines[-1]:
            lines[-1] = translate_ui_text(code, lines[-1])
        new_desc = "\n".join(lines)
        if new_desc != embed.description:
            embed.description = _clip(new_desc, _LIMIT_EMBED_DESC)

    if embed.footer and embed.footer.text:
        new_footer = _clip(translate_ui_text(code, embed.footer.text), _LIMIT_EMBED_FOOTER)
        if new_footer != embed.footer.text:
            embed.set_footer(text=new_footer, icon_url=embed.footer.icon_url)

    if embed.author and embed.author.name:
        new_author = _clip(translate_ui_text(code, embed.author.name), _LIMIT_EMBED_AUTHOR)
        if new_author != embed.author.name:
            embed.set_author(name=new_author, url=embed.author.url, icon_url=embed.author.icon_url)

    return embed


def _localize_transcribe_embed(code: str, embed: discord.Embed) -> discord.Embed:
    """Localiza solo la interfaz de `/transcribe` preservando intacta la transcripción."""
    title = embed.title or ""
    es_base = _TRANSCRIBE_TITLES["es"]
    target_base = _TRANSCRIBE_TITLES[code]
    if title == es_base:
        embed.title = target_base
    elif title.startswith(f"{es_base} · "):
        embed.title = _clip(f"{target_base} · {title[len(es_base) + 3 :]}", _LIMIT_EMBED_TITLE)

    if embed.description and "Transcripción completa adjunta en **transcripcion.txt**." in embed.description:
        lines = embed.description.split("\n")
        if lines and "Transcripción completa adjunta en **transcripcion.txt**." in lines[-1]:
            lines[-1] = translate_ui_text(code, lines[-1])
            embed.description = _clip("\n".join(lines), _LIMIT_EMBED_DESC)

    if embed.footer and embed.footer.text:
        new_footer = _clip(translate_ui_text(code, embed.footer.text), _LIMIT_EMBED_FOOTER)
        if new_footer != embed.footer.text:
            embed.set_footer(text=new_footer, icon_url=embed.footer.icon_url)

    return embed


def localize_embed(lang: str, embed: discord.Embed) -> discord.Embed:
    """Localiza un `discord.Embed` in-place respetando todos los límites de Discord.

    Es idempotente y nunca corrompe la salida traducida de `/translate` ni el texto de `/transcribe`.
    """
    code = normalize_lang(lang)
    if code == "es" or embed is None or not isinstance(embed, discord.Embed):
        return embed

    if _is_translate_result_embed(embed):
        return _localize_translate_embed(code, embed)

    if _is_transcribe_result_embed(embed):
        return _localize_transcribe_embed(code, embed)

    if embed.title:
        new_title = _clip(translate_ui_text(code, embed.title), _LIMIT_EMBED_TITLE)
        if new_title != embed.title:
            embed.title = new_title

    if embed.description:
        new_desc = _clip(translate_ui_text(code, embed.description), _LIMIT_EMBED_DESC)
        if new_desc != embed.description:
            embed.description = new_desc

    if embed.author and embed.author.name:
        new_author = _clip(translate_ui_text(code, embed.author.name), _LIMIT_EMBED_AUTHOR)
        if new_author != embed.author.name:
            embed.set_author(name=new_author, url=embed.author.url, icon_url=embed.author.icon_url)

    if embed.footer and embed.footer.text:
        new_footer = _clip(translate_ui_text(code, embed.footer.text), _LIMIT_EMBED_FOOTER)
        if new_footer != embed.footer.text:
            embed.set_footer(text=new_footer, icon_url=embed.footer.icon_url)

    for idx, field in enumerate(list(embed.fields)):
        f_name = field.name or ""
        f_val = field.value or ""
        new_name = _clip(translate_ui_text(code, f_name), _LIMIT_FIELD_NAME) if f_name else f_name
        new_val = _clip(translate_ui_text(code, f_val), _LIMIT_FIELD_VALUE) if f_val else f_val
        if new_name != f_name or new_val != f_val:
            embed.set_field_at(idx, name=new_name, value=new_val, inline=field.inline)

    return embed


def localize_view(lang: str, view: discord.ui.View) -> discord.ui.View:
    """Localiza botones y selects de un `discord.ui.View` (omite `HelpView` y `LayoutView`, ya nativos)."""
    code = normalize_lang(lang)
    if code == "es" or view is None:
        return view

    if (
        isinstance(view, discord.ui.LayoutView)
        or type(view).__name__ in ("HelpView", "HelpLayoutView")
        or getattr(view, "_null_i18n_skip", False) is True
    ):
        return view

    for item in getattr(view, "children", ()):
        if isinstance(item, discord.ui.Button):
            if item.label:
                new_label = _clip(translate_ui_text(code, item.label), _LIMIT_BUTTON_LABEL)
                if new_label != item.label:
                    item.label = new_label
        elif isinstance(item, discord.ui.Select):
            if item.placeholder:
                new_ph = _clip(translate_ui_text(code, item.placeholder), _LIMIT_SELECT_PLACEHOLDER)
                if new_ph != item.placeholder:
                    item.placeholder = new_ph
            for opt in getattr(item, "options", ()):
                if opt.label:
                    new_ol = _clip(translate_ui_text(code, opt.label), _LIMIT_SELECT_OPTION)
                    if new_ol != opt.label:
                        opt.label = new_ol
                if opt.description:
                    new_od = _clip(translate_ui_text(code, opt.description), _LIMIT_SELECT_OPTION)
                    if new_od != opt.description:
                        opt.description = new_od
        else:
            # Otros selectores (ChannelSelect, RoleSelect, UserSelect, MentionableSelect)
            ph = getattr(item, "placeholder", None)
            if isinstance(ph, str) and ph:
                new_ph = _clip(translate_ui_text(code, ph), _LIMIT_SELECT_PLACEHOLDER)
                if new_ph != ph:
                    item.placeholder = new_ph

    return view


def _localize_modal_select(code: str, item: Any) -> None:
    if isinstance(item, discord.ui.Select):
        if item.placeholder:
            new_ph = _clip(translate_ui_text(code, item.placeholder), _LIMIT_SELECT_PLACEHOLDER)
            if new_ph != item.placeholder:
                item.placeholder = new_ph
        for opt in getattr(item, "options", ()):
            if opt.label:
                new_ol = _clip(translate_ui_text(code, opt.label), _LIMIT_SELECT_OPTION)
                if new_ol != opt.label:
                    opt.label = new_ol
            if opt.description:
                new_od = _clip(translate_ui_text(code, opt.description), _LIMIT_SELECT_OPTION)
                if new_od != opt.description:
                    opt.description = new_od
    else:
        ph = getattr(item, "placeholder", None)
        if isinstance(ph, str) and ph:
            new_ph = _clip(translate_ui_text(code, ph), _LIMIT_SELECT_PLACEHOLDER)
            if new_ph != ph:
                item.placeholder = new_ph


def localize_modal(lang: str, modal: discord.ui.Modal) -> discord.ui.Modal:
    """Localiza el título, etiquetas `discord.ui.Label` y campos de un `discord.ui.Modal`."""
    code = normalize_lang(lang)
    if code == "es" or modal is None:
        return modal

    if getattr(modal, "title", None):
        new_title = _clip(translate_ui_text(code, modal.title), _LIMIT_MODAL_TITLE)
        if new_title != modal.title:
            modal.title = new_title

    label_cls = getattr(discord.ui, "Label", None)
    for child in getattr(modal, "children", ()):
        if label_cls is not None and isinstance(child, label_cls):
            if getattr(child, "text", None):
                new_text = _clip(translate_ui_text(code, child.text), _LIMIT_TEXT_INPUT_LABEL)
                if new_text != child.text:
                    child.text = new_text
            if getattr(child, "description", None):
                new_desc = _clip(translate_ui_text(code, child.description), _LIMIT_TEXT_INPUT_PLACEHOLDER)
                if new_desc != child.description:
                    child.description = new_desc
            inner = getattr(child, "component", None)
            if isinstance(inner, discord.ui.TextInput):
                if inner.placeholder:
                    new_ph = _clip(translate_ui_text(code, inner.placeholder), _LIMIT_TEXT_INPUT_PLACEHOLDER)
                    if new_ph != inner.placeholder:
                        inner.placeholder = new_ph
            elif inner is not None:
                _localize_modal_select(code, inner)
        elif isinstance(child, discord.ui.TextInput):
            if child.label:
                new_lbl = _clip(translate_ui_text(code, child.label), _LIMIT_TEXT_INPUT_LABEL)
                if new_lbl != child.label:
                    child.label = new_lbl
            if child.placeholder:
                new_ph = _clip(translate_ui_text(code, child.placeholder), _LIMIT_TEXT_INPUT_PLACEHOLDER)
                if new_ph != child.placeholder:
                    child.placeholder = new_ph
        elif isinstance(child, discord.ui.Select):
            _localize_modal_select(code, child)

    return modal


def _localize_call_args(
    lang: str,
    args: tuple[Any, ...],
    kwargs: dict[str, Any],
    *,
    content_is_pos0: bool = False,
) -> tuple[tuple[Any, ...], dict[str, Any]]:
    new_args = args
    if content_is_pos0 and args and isinstance(args[0], str):
        new_args = (translate_ui_text(lang, args[0]), *args[1:])

    new_kwargs = dict(kwargs)
    content = new_kwargs.get("content")
    if isinstance(content, str):
        new_kwargs["content"] = translate_ui_text(lang, content)

    embed = new_kwargs.get("embed")
    if isinstance(embed, discord.Embed):
        new_kwargs["embed"] = localize_embed(lang, embed)

    embeds = new_kwargs.get("embeds")
    if embeds is not None and embeds is not discord.utils.MISSING and isinstance(embeds, Sequence):
        localized_list = [
            localize_embed(lang, e) if isinstance(e, discord.Embed) else e for e in embeds
        ]
        new_kwargs["embeds"] = tuple(localized_list) if isinstance(embeds, tuple) else localized_list

    view = new_kwargs.get("view")
    if isinstance(view, discord.ui.LayoutView):
        return new_args, new_kwargs
    if isinstance(view, discord.ui.View):
        new_kwargs["view"] = localize_view(lang, view)

    return new_args, new_kwargs


class _LocalizedResponseProxy:
    """Proxy transparente sobre `interaction.response` compatible con objetos `__slots__`."""

    __slots__ = ("_inner", "_lang")

    def __init__(self, inner: Any, lang: str) -> None:
        self._inner = inner
        self._lang = lang

    async def send_message(self, *args: Any, **kwargs: Any) -> Any:
        new_args, new_kwargs = _localize_call_args(self._lang, args, kwargs, content_is_pos0=True)
        return await self._inner.send_message(*new_args, **new_kwargs)

    async def edit_message(self, *args: Any, **kwargs: Any) -> Any:
        new_args, new_kwargs = _localize_call_args(self._lang, args, kwargs, content_is_pos0=False)
        return await self._inner.edit_message(*new_args, **new_kwargs)

    async def send_modal(self, modal: Any, *args: Any, **kwargs: Any) -> Any:
        if isinstance(modal, discord.ui.Modal):
            localize_modal(self._lang, modal)
        return await self._inner.send_modal(modal, *args, **kwargs)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)


class _LocalizedFollowupProxy:
    """Proxy transparente sobre `interaction.followup` compatible con objetos `__slots__`."""

    __slots__ = ("_inner", "_lang")

    def __init__(self, inner: Any, lang: str) -> None:
        self._inner = inner
        self._lang = lang

    async def send(self, *args: Any, **kwargs: Any) -> Any:
        new_args, new_kwargs = _localize_call_args(self._lang, args, kwargs, content_is_pos0=True)
        return await self._inner.send(*new_args, **new_kwargs)

    async def edit_message(self, *args: Any, **kwargs: Any) -> Any:
        new_args, new_kwargs = _localize_call_args(self._lang, args, kwargs, content_is_pos0=False)
        return await self._inner.edit_message(*new_args, **new_kwargs)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)


_EDIT_ORIG_PATCHED = False


def _ensure_interaction_edit_original_patched() -> None:
    """Instala una sola vez un hook ligero en `discord.Interaction.edit_original_response`.

    Necesario porque `discord.Interaction` usa `__slots__` y no permite sobrescribir
    el método por instancia en interacciones reales de Discord (incluyendo interacciones
    de componentes y modales). Cuando la interacción no tiene idioma no-ES en `extras`,
    solo hace una búsqueda O(1) en el diccionario y llama al método original.
    """
    global _EDIT_ORIG_PATCHED
    if _EDIT_ORIG_PATCHED:
        return
    orig = discord.Interaction.edit_original_response
    if getattr(orig, "_null_i18n_patched", False) is True:
        _EDIT_ORIG_PATCHED = True
        return

    @functools.wraps(orig)
    async def _wrapped_edit_original(self: discord.Interaction, *args: Any, **kwargs: Any) -> Any:
        extras = getattr(self, "extras", None)
        lang = extras.get("_null_i18n_lang") if isinstance(extras, dict) else None
        if lang and lang != "es":
            args, kwargs = _localize_call_args(lang, args, kwargs, content_is_pos0=False)
        return await orig(self, *args, **kwargs)

    _wrapped_edit_original._null_i18n_patched = True  # type: ignore[attr-defined]
    discord.Interaction.edit_original_response = _wrapped_edit_original  # type: ignore[method-assign]
    _EDIT_ORIG_PATCHED = True


def _is_interaction_wrapped(interaction: Any) -> bool:
    extras = getattr(interaction, "extras", None)
    if isinstance(extras, dict) and extras.get("_null_i18n_wrapped") is True:
        return True
    return getattr(interaction, "_null_i18n_wrapped", False) is True


def wrap_interaction_for_lang(interaction: discord.Interaction, lang: str) -> None:
    """Envuelve idempotentemente una interacción (slash, componente o modal) para localizar sus salidas.

    Intercepta `response.send_message`, `response.edit_message`, `response.send_modal`,
    `followup.send`, `followup.edit_message` y `edit_original_response`.
    No hace nada cuando `lang == "es"` o la interacción ya fue envuelta.
    """
    code = normalize_lang(lang)
    if code == "es" or interaction is None or _is_interaction_wrapped(interaction):
        return

    # Marca la interacción (soporta tanto `discord.Interaction` con `__slots__` como mocks en tests).
    extras = getattr(interaction, "extras", None)
    if isinstance(extras, dict):
        extras["_null_i18n_wrapped"] = True
        extras["_null_i18n_lang"] = code
    try:
        interaction._null_i18n_wrapped = True  # type: ignore[attr-defined]
        interaction._null_i18n_lang = code  # type: ignore[attr-defined]
    except AttributeError:
        pass

    # 1. Envolver `interaction.response` (vía slot `_cs_response` en reales, o atributo en mocks).
    try:
        orig_response = interaction.response
    except AttributeError:
        orig_response = None
    if orig_response is not None and not isinstance(orig_response, _LocalizedResponseProxy):
        proxy_resp = _LocalizedResponseProxy(orig_response, code)
        if "_cs_response" in getattr(type(interaction), "__slots__", ()):
            interaction._cs_response = proxy_resp  # type: ignore[attr-defined]
        else:
            try:
                interaction.response = proxy_resp  # type: ignore[misc]
            except AttributeError:
                pass

    # 2. Envolver `interaction.followup` (vía slot `_cs_followup` en reales, o atributo en mocks).
    try:
        orig_followup = interaction.followup
    except AttributeError:
        orig_followup = None
    if orig_followup is not None and not isinstance(orig_followup, _LocalizedFollowupProxy):
        proxy_fu = _LocalizedFollowupProxy(orig_followup, code)
        if "_cs_followup" in getattr(type(interaction), "__slots__", ()):
            interaction._cs_followup = proxy_fu  # type: ignore[attr-defined]
        else:
            try:
                interaction.followup = proxy_fu  # type: ignore[misc]
            except AttributeError:
                pass

    # 3. Envolver `interaction.edit_original_response`.
    if isinstance(interaction, discord.Interaction):
        _ensure_interaction_edit_original_patched()
    else:
        orig_edit = getattr(interaction, "edit_original_response", None)
        if callable(orig_edit) and getattr(orig_edit, "_null_i18n_wrapped_fn", False) is not True:

            async def _wrapped_edit(*args: Any, **kwargs: Any) -> Any:
                new_args, new_kwargs = _localize_call_args(code, args, kwargs, content_is_pos0=False)
                return await orig_edit(*new_args, **new_kwargs)

            _wrapped_edit._null_i18n_wrapped_fn = True  # type: ignore[attr-defined]
            try:
                interaction.edit_original_response = _wrapped_edit  # type: ignore[method-assign]
            except AttributeError:
                pass


class NullCommandTranslator(app_commands.Translator):
    """Traductor nativo de `app_commands` para el menú `/` de Discord en los 7 idiomas."""

    _TRANSLATABLE_LOCATIONS = frozenset(
        {
            app_commands.TranslationContextLocation.command_description,
            app_commands.TranslationContextLocation.group_description,
            app_commands.TranslationContextLocation.parameter_description,
            app_commands.TranslationContextLocation.choice_name,
            app_commands.TranslationContextLocation.other,
        }
    )

    async def translate(
        self,
        string: app_commands.locale_str,
        locale: discord.Locale,
        context: app_commands.TranslationContextTypes,
    ) -> str | None:
        lang = DISCORD_LOCALE_MAP.get(locale)
        if not lang:
            return None

        location = getattr(context, "location", None)
        if location is not None and location not in self._TRANSLATABLE_LOCATIONS:
            return None

        raw = str(string.message or "").strip()
        if not raw:
            return None

        lang_idx = _LANG_INDEX[lang]
        direct = _COMMAND_DESCRIPTIONS.get(raw)
        if direct is not None:
            return _clip(direct[lang_idx], _LIMIT_COMMAND_DESC)

        translated = translate_ui_text(lang, raw)
        if translated == raw:
            return None
        return _clip(translated, _LIMIT_COMMAND_DESC)


__all__ = [
    "DISCORD_LOCALE_MAP",
    "NullCommandTranslator",
    "SUPPORTED_LANGS",
    "TARGET_LANGS",
    "localize_embed",
    "localize_modal",
    "localize_view",
    "normalize_lang",
    "translate_ui_text",
    "wrap_interaction_for_lang",
]
