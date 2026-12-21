"""The Discord page in Settings: a bot of your own that lets friends start servers."""
from PyQt5 import QtWidgets as W

from . import care, discord_bot


class DiscordPage(W.QWidget):
    def __init__(self, win):
        super().__init__(objectName="page")
        self.win, self.found = win, None
        col = W.QVBoxLayout(self)
        col.setContentsMargins(26, 22, 26, 18)
        col.addWidget(W.QLabel("Discord", objectName="title"))
        col.addWidget(W.QLabel("Friends can start a server by mentioning your bot in a channel: “@Servers start Valheim”. "
                               "Any other mention gets the list of servers and who's up. It works while this app is closed. "
                               "To only receive alerts in Discord you don't need this: use a webhook on the Alerts page.",
                               objectName="muted", wordWrap=True))
        box = W.QGroupBox("Bot")
        form = W.QFormLayout(box)
        form.setHorizontalSpacing(18)
        self.on = W.QCheckBox("Let friends start servers from Discord")
        self.token = W.QLineEdit(echoMode=W.QLineEdit.Password)
        self.channel = W.QLineEdit(placeholderText="A long number")
        self.channel.setMaximumWidth(260)
        self.which = W.QLabel(objectName="muted", wordWrap=True)
        form.addRow("", self.on)
        form.addRow("Bot token", self.token)
        form.addRow("Channel ID", self.channel)
        form.addRow("They can start", self.which)
        self.save_b = W.QPushButton("Check and save", objectName="primary", clicked=self.save)
        row = W.QHBoxLayout()
        row.setSpacing(12)
        row.addWidget(self.save_b)
        self.state = W.QLabel(objectName="muted", wordWrap=True)
        row.addWidget(self.state, 1)
        form.addRow("", row)
        col.addWidget(box)
        box = W.QGroupBox("How to make the bot")
        inner = W.QVBoxLayout(box)
        inner.addWidget(W.QLabel(
            "1. Go to <a href='https://discord.com/developers/applications'>discord.com/developers/applications</a>, click New "
            "Application and give it a name, such as Servers.<br>"
            "2. On its Bot page, click Reset Token and copy the token into this page.<br>"
            "3. On its OAuth2 page, tick bot under Scopes, then View Channels, Send Messages and Read Message History. Open "
            "the address it makes, and add the bot to your Discord server.<br>"
            "4. In Discord, turn on Developer Mode under Settings, Advanced. Right-click the channel, choose Copy Channel ID, "
            "and paste it here.<br>"
            "5. On the Automation tab of each server that friends may start, tick Friends can start it.",
            objectName="muted", wordWrap=True, openExternalLinks=True))
        inner.addWidget(W.QLabel("Everyone who can write in that channel can start those servers. The bot can't stop or change "
                                 "anything. The token is kept in a file with the app's data and only sent to Discord. Anyone "
                                 "who has it controls the bot, so don't share it.", objectName="muted", wordWrap=True))
        col.addWidget(box)
        col.addStretch(1)
        self.fill()
        self.on.toggled.connect(lambda _: self.buttons())
        self.token.textChanged.connect(lambda _: self.buttons())
        self.channel.textChanged.connect(lambda _: self.buttons())

    def fill(self):
        mine = care.discord()
        self.on.setChecked(bool(mine["on"]))
        self.channel.setText(mine["channel"])
        self.token.clear()
        self.token.setPlaceholderText("Leave empty to keep the one you entered" if discord_bot.token() else "")
        if self.found:
            self.state.setText("Saved. {} listens in #{}, within a minute.".format(*self.found) if mine["on"] else "The bot is off.")
        else:
            self.state.setText("The bot is on." if mine["on"] else "The bot is off.")
        self.buttons()

    def showEvent(self, event):
        super().showEvent(event)
        names = [s.name for s in self.win.servers if care.rules(s.id)["friends"]]
        self.which.setText(", ".join(names) or "Nothing yet. Tick Friends can start it on a server's Automation tab.")

    def plan(self):
        return {"on": self.on.isChecked(), "channel": self.channel.text().strip()}

    def buttons(self):
        new, has = self.plan(), bool(self.token.text().strip() or discord_bot.token())
        changed = new != care.discord() or bool(self.token.text().strip())
        self.save_b.setEnabled(not self.win.job and changed and (not new["on"] or bool(has and new["channel"])))

    def save(self):
        new, typed = self.plan(), self.token.text().strip()

        def work(_):
            self.found = None
            if typed:
                discord_bot.save_token(typed)
            if new["on"]:
                self.found = discord_bot.check(discord_bot.token(), new["channel"])
            care.save_discord(new)
        self.win.run_job("Saving Discord", work, done=self.fill)
