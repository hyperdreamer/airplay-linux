"""Accessible, non-secret-leaking prompts for the operations dashboard.

Every prompt here is a *decision surface*, not a decision maker: the presenter
opens it with typed evidence (a pairing challenge, a set of sizes, a recovery
record) and reads back a single answer.  The dialogs never contact the backend,
never touch the keyring and never decide what to do next.

Secrets get special care.  A PIN or password lives only in the Qt line edit while
the prompt is open; :meth:`PairingDialog.take_input` hands back one
:class:`~airplay_linux.domain.operations.SensitiveText` and clears the widget in
the same call, so no item data, tooltip, label, window title or activity record
ever contains it.  The value is masked on screen and marked as sensitive input so
input methods do not keep a prediction history of it.

The safe answer is the default one everywhere it matters: ``Keep`` keeps the
session, ``Keep`` keeps the orphan output, and the resolution prompt commits
nothing until the user explicitly confirms it.

Decisions that need a *typed input* or a *destructive confirmation* are modal
windows.  :class:`ConfirmStopDialog`, :class:`ResolutionDialog` and
:class:`OrphanDialog` are also modal *to their owner*: while the user is deciding
the dashboard must not accept another command.  :class:`PairingDialog` is the
exception.  The design's pairing projection keeps ``Retry`` available on the
dashboard, so the prompt must not be a window-modal child of it; it remains an
explicit modal window (the active-modal slot) but does not own the dashboard.

The design's state matrix presents the audio decision (``Retry audio`` /
``Start video only`` / ``Cancel``) and the cleanup recovery (``Retry cleanup`` /
``Keep for manual cleanup`` / ``Stop``) as explicit labelled choices inside the
selected pane, so those live in :mod:`airplay_linux.ui.window` next to the notice
that explains them instead of hiding behind another dialog.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Final

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QCloseEvent, QHideEvent
from PySide6.QtWidgets import (
    QButtonGroup,
    QComboBox,
    QDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QRadioButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from airplay_linux.domain.operations import ChallengeView, SensitiveText
from airplay_linux.domain.relay import relay_credential_representable
from airplay_linux.domain.records import RecoveryItem
from airplay_linux.domain.resources import MirrorVideoPolicy, Mode, Size
from airplay_linux.ui.state import Action

_MODE_LABELS: dict[Mode, str] = {
    Mode.MIRROR: "Mirror",
    Mode.VIRTUAL: "Virtual display",
}

#: The only choices a pairing prompt may render.  The projection decides whether
#: each one is offered; the dialog never invents an extra command.
_PAIRING_ACTIONS: Final[frozenset[Action]] = frozenset(
    {Action.submit_pairing, Action.submit_credential, Action.cancel, Action.retry}
)


@dataclass(frozen=True, kw_only=True)
class PairingAnswer:
    """One explicit pairing choice and its one-shot secret, if any.

    ``None`` from a dialog factory still means ordinary dismissal or
    invalidation.  An explicit Cancel/Retry must remain distinguishable from
    that safe no-op, so the concrete factory returns this value for every
    button-driven choice.  The secret is excluded from the representation even
    though :class:`SensitiveText` is itself redacted.
    """

    action: Action
    value: SensitiveText | None = field(default=None, repr=False)


class _DecisionDialog(QDialog):
    """Prompt scaffold: explanatory text plus explicit text buttons.

    ``blocks_owner`` (the default) makes a destructive confirmation modal to the
    window that opened it: Qt blocks that window and delivers ``WindowBlocked``
    to it while the decision is pending.  ``blocks_owner=False`` keeps the prompt
    an explicit modal window but drops the Qt parent relation, so the owner stays
    usable.  Only the pairing prompt needs that; see :class:`PairingDialog`.
    """

    def __init__(
        self,
        title: str,
        object_name: str,
        parent: QWidget | None = None,
        *,
        blocks_owner: bool = True,
    ) -> None:
        # Qt blocks every window in a modal dialog's parent chain, so a prompt
        # that must leave its owner usable cannot be parented to it.  The owner
        # is still used for iconography and lifetime below.
        super().__init__(parent if blocks_owner else None)
        self.setObjectName(object_name)
        self.setWindowTitle(title)
        if blocks_owner:
            self.setModal(True)
        else:
            # Window-modal, not application-modal: the prompt takes the active
            # modal slot but only ever blocks its own transient children (none),
            # so the dashboard keeps receiving input.  This must stay the last
            # modality statement: ``setModal(True)`` would promote a NonModal
            # prompt to ApplicationModal and block every window again.
            self.setWindowModality(Qt.WindowModality.WindowModal)
            if parent is not None:
                self.setWindowIcon(parent.windowIcon())
                # Without a Qt parent the prompt is not closed or destroyed with
                # the dashboard; end it explicitly so a typed secret never
                # outlives the window that opened it.
                parent.destroyed.connect(self._owner_destroyed)
                # Leave a dashboard usable only in a way that also keeps its
                # secrets transient: the owner closes this prompt (wiping the
                # field) before it emits any command, so the command supersedes
                # the attempt instead of leaving a PIN behind.
                track = getattr(parent, "track_prompt", None)
                if callable(track):
                    track(self)
        # Prompts carry several explanatory sentences; keep them readable.
        self.setMinimumWidth(420)
        self._layout = QVBoxLayout(self)
        self._layout.setContentsMargins(16, 12, 16, 12)
        self._layout.setSpacing(8)
        self._layout.addWidget(self._heading(title))

    def _owner_destroyed(self, *_args: object) -> None:
        """The window that opened a non-owning prompt went away; wipe and close."""
        self.close()

    def _heading(self, text: str) -> QLabel:
        heading = QLabel(text, self)
        heading.setObjectName("promptHeading")
        font = heading.font()
        font.setBold(True)
        heading.setFont(font)
        heading.setWordWrap(True)
        return heading

    def _body(self, text: str) -> QLabel:
        label = QLabel(text, self)
        label.setWordWrap(True)
        label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self._layout.addWidget(label)
        return label

    def _button_row(
        self,
        *,
        confirm_text: str,
        confirm_name: str,
        confirm_slot: object,
        cancel_text: str,
        cancel_name: str,
        confirm_is_default: bool = True,
    ) -> QPushButton:
        row = QHBoxLayout()
        row.addStretch(1)
        confirm = QPushButton(confirm_text, self)
        confirm.setObjectName(confirm_name)
        confirm.setAccessibleName(confirm_text)
        confirm.setDefault(confirm_is_default)
        confirm.setAutoDefault(confirm_is_default)
        confirm.clicked.connect(confirm_slot)  # type: ignore[arg-type]
        cancel = QPushButton(cancel_text, self)
        cancel.setObjectName(cancel_name)
        cancel.setAccessibleName(cancel_text)
        cancel.setDefault(not confirm_is_default)
        cancel.setAutoDefault(not confirm_is_default)
        cancel.clicked.connect(self.reject)
        row.addWidget(confirm)
        row.addWidget(cancel)
        self._layout.addLayout(row)
        # The safe answer holds the initial focus when it is not the confirm one.
        (confirm if confirm_is_default else cancel).setFocus(Qt.FocusReason.OtherFocusReason)
        return confirm


class PairingDialog(_DecisionDialog):
    """Transient PIN or password entry for one receiver's pairing challenge.

    The prompt renders exactly the pairing choices its projection offered.  A
    pairing that has not retained an output may be retried blindly; one that
    already owns an output may only submit the challenge or cancel (which
    removes the output), so Retry is absent there.  Callers that hold the
    projection may pass ``actions`` explicitly instead of relying on that
    derivation.

    The prompt is an explicit modal window, but it deliberately does not own the
    dashboard: Qt blocks a modal dialog's owner window, and the pairing
    projection keeps ``Retry`` available on the dashboard while a challenge is
    open.  Pass ``parent`` for the window icon and so the prompt ends when that
    window goes away; the dashboard stays usable.  A caller that acts on a
    dashboard command while this prompt is open closes the prompt first
    (:meth:`~airplay_linux.ui.window.MainWindow.track_prompt`), so the typed
    secret never outlives the command that superseded the attempt.  A dashboard
    parent that exposes that hook adopts the prompt automatically.

    Every way of leaving this prompt - accept, ``done``, reject, Escape, the
    window close button, or a programmatic close/hide - wipes the line edit and
    its undo history.  Only an explicit submit hands the secret to
    :meth:`take_input`, exactly once.
    """

    retry_requested = Signal()
    relay_submitted = Signal()
    relay_cancelled = Signal()

    def __init__(
        self,
        challenge: ChallengeView,
        receiver_label: str | None = None,
        retained_output: str | None = None,
        actions: frozenset[Action] | None = None,
        parent: QWidget | None = None,
        *,
        relay: bool = False,
    ) -> None:
        if not isinstance(challenge, ChallengeView):
            raise TypeError("PairingDialog requires a ChallengeView")
        super().__init__(
            "Pair with receiver", "pairingDialog", parent, blocks_owner=False
        )
        self._challenge = challenge
        self._relay = relay
        self._input: SensitiveText | None = None
        self._action: Action | None = None
        self._actions = self._pairing_actions(actions, retained_output, relay=relay)
        self._submit: QPushButton | None = None
        self._pin = challenge.credential_kind == "pin"
        noun = "PIN" if self._pin else "password"

        identity = receiver_label or str(challenge.receiver_id)
        self._body(f"Pairing with {identity}.")
        self._body(
            f"Enter the {noun} shown by the receiver. The {noun} is used once and "
            "is never stored, displayed back, or written to the activity log."
        )
        if not self._relay:
            self._body(self._expiry_text(challenge))
        if retained_output:
            self._body(
                f"The output {retained_output} is still owned by this session. "
                "Cancelling this prompt stops the attempt, and the retained output is "
                "then removed."
            )

        self._field = QLineEdit(self)
        self._field.setObjectName("secretField")
        self._field.setEchoMode(QLineEdit.EchoMode.Password)
        self._field.setInputMethodHints(
            Qt.InputMethodHint.ImhSensitiveData | Qt.InputMethodHint.ImhNoPredictiveText
        )
        self._field.setPlaceholderText(noun)
        self._field.setAccessibleName(f"Pairing {noun}")
        self._field.setToolTip(
            f"Type the {noun} the receiver is showing; it is used once and not saved"
        )
        self._field.textChanged.connect(self._sync_submit)
        self._layout.addWidget(self._field)

        self._feedback = self._body("")
        self._feedback.setObjectName("secretValidationFeedback")
        self._feedback.setStyleSheet("color: #b00020;")
        self._feedback.setVisible(False)

        self._build_actions(noun)
        self._sync_submit(self._field.text())

    # ------------------------------------------------------------------ public API

    def take_input(self) -> SensitiveText | None:
        """Hand the secret to the caller exactly once, then forget it."""
        value, self._input = self._input, None
        if (
            self._relay
            and value is None
            and self._field.isEnabled()
            and not self._field.isReadOnly()
        ):
            text = self._field.text()
            error = self._validate_raw(text)
            if error is None:
                value = SensitiveText(text)
                self._clear_field()
            else:
                self._show_validation(error)
        return value

    def take_result(self) -> PairingAnswer | None:
        """Hand back one explicit action, consuming any submitted secret."""
        action, self._action = self._action, None
        if action is None:
            self._input = None
            return None
        return PairingAnswer(action=action, value=self.take_input())

    def confirm_input(self) -> None:
        """Accept the typed secret if there is one; blank input is not submitted."""
        text = self._field.text()
        if self._relay:
            error = self._validate_raw(text)
            if error is not None:
                self._show_validation(error)
                return
            self._action = Action.submit_credential
            self._input = SensitiveText(text)
            self._clear_field()
            self.set_submitting()
            self.relay_submitted.emit()
            return
        if not text.strip():
            return
        self._action = Action.submit_pairing
        self._input = SensitiveText(text)
        self._clear_field()
        self.accept()

    # ---------------------------------------------------- completion lifecycle

    def accept(self) -> None:  # noqa: D102 - Qt override
        # A direct accept completes the prompt without a submitted secret, so the
        # typed text must not survive the close.
        self._clear_field()
        super().accept()

    def reject(self) -> None:  # noqa: D102 - Qt override
        self._input = None
        self._clear_field()
        super().reject()

    def done(self, result: int) -> None:  # noqa: D102 - Qt override
        # Inherited completion paths (``done(Accepted)``/``done(Rejected)``) bypass
        # accept/reject entirely; clear there too so no exit retains the secret.
        # Only an explicit submit may leave its one-shot value pending.
        if int(result) != int(QDialog.DialogCode.Accepted):
            self._input = None
        self._clear_field()
        super().done(result)

    def close(self) -> bool:  # noqa: D102 - Qt override
        # ``QWidget.close`` on a dialog that has never been shown does not deliver
        # a close event, so clear before delegating rather than only in closeEvent.
        # Closing also abandons any submit that was never taken.
        self._input = None
        self._clear_field()
        return super().close()

    def closeEvent(self, event: QCloseEvent) -> None:  # noqa: N802 - Qt override
        self._input = None
        self._clear_field()
        super().closeEvent(event)

    def hideEvent(self, event: QHideEvent) -> None:  # noqa: N802 - Qt override
        # A presenter may hide the prompt instead of closing it.  The one-shot
        # handoff from an explicit submit survives, because accepting the dialog
        # hides it before the presenter calls take_input.
        self._clear_field()
        super().hideEvent(event)

    # ---------------------------------------------------------------- internals

    def _build_actions(self, noun: str) -> None:
        """Render exactly the offered pairing choices, in reading order."""
        row = QHBoxLayout()
        row.addStretch(1)
        first: QPushButton | None = None
        if Action.submit_pairing in self._actions or Action.submit_credential in self._actions:
            submit = QPushButton(f"Submit {noun}", self)
            submit.setObjectName("pairingSubmitButton")
            submit.setAccessibleName(f"Submit {noun}")
            submit.setDefault(True)
            submit.setAutoDefault(True)
            submit.clicked.connect(self.confirm_input)
            row.addWidget(submit)
            self._submit = submit
            first = submit
        if Action.cancel in self._actions:
            cancel = QPushButton("Cancel", self)
            cancel.setObjectName("pairingCancelButton")
            cancel.setAccessibleName("Cancel")
            cancel.setDefault(False)
            cancel.setAutoDefault(False)
            cancel.clicked.connect(self._cancel)
            row.addWidget(cancel)
            if first is None:
                first = cancel
        if Action.retry in self._actions:
            retry = QPushButton("Retry", self)
            retry.setObjectName("pairingRetryButton")
            retry.setAccessibleName("Retry pairing")
            retry.setToolTip("Retry pairing with a fresh PIN or password")
            retry.setDefault(False)
            retry.setAutoDefault(False)
            retry.clicked.connect(self._retry)
            row.addWidget(retry)
            if first is None:
                first = retry
        self._layout.addLayout(row)
        if first is not None:
            first.setFocus(Qt.FocusReason.OtherFocusReason)

    def _cancel(self) -> None:
        """Preserve an explicit Cancel for the presenter after closing."""
        self._action = Action.cancel
        if self._relay:
            self.relay_cancelled.emit()
        self.reject()

    def _retry(self) -> None:
        """Abandon this attempt and ask the presenter for a fresh challenge."""
        self._action = Action.retry
        self.reject()
        self.retry_requested.emit()

    @staticmethod
    def _pairing_actions(
        actions: frozenset[Action] | None, retained_output: str | None, *, relay: bool,
    ) -> frozenset[Action]:
        if relay:
            resolved = frozenset(actions or {Action.submit_credential, Action.cancel})
            if resolved != frozenset({Action.submit_credential, Action.cancel}):
                raise ValueError("relay PairingDialog must offer submit and cancel only")
            return resolved
        if actions is None:
            # Mirrors the projection's pairing branch: a blind retry is not the
            # design's action while an output is still owned.
            if retained_output is None:
                return frozenset(
                    {Action.submit_pairing, Action.cancel, Action.retry}
                )
            return frozenset({Action.submit_pairing, Action.cancel})
        resolved = frozenset(actions)
        if not resolved:
            raise ValueError("PairingDialog needs at least one action")
        unknown = resolved - _PAIRING_ACTIONS
        if unknown:
            names = ", ".join(sorted(action.value for action in unknown))
            raise ValueError(f"PairingDialog cannot offer {names}")
        return resolved

    def _sync_submit(self, text: str) -> None:
        if self._submit is not None:
            self._submit.setEnabled(
                bool(text if self._relay else text.strip())
                and self._field.isEnabled()
                and not self._field.isReadOnly()
            )

    def set_submitting(self) -> None:
        self._field.setEnabled(False)
        if self._submit is not None:
            self._submit.setEnabled(False)

    def set_observing(self) -> None:
        self._field.setEnabled(True)
        self._field.setReadOnly(True)
        if self._submit is not None:
            self._submit.setEnabled(False)

    def _validate_raw(self, text: str) -> str | None:
        if not text:
            return "Invalid value. Enter the value shown by the receiver."
        if "\x00" in text:
            return "Invalid value. The value contains an unsupported character."
        try:
            text.encode()
        except UnicodeEncodeError:
            return "Invalid value. The value cannot be represented by this system."
        if not relay_credential_representable(text):
            return "Invalid value. The value cannot begin with a dash."
        return None

    def _show_validation(self, message: str) -> None:
        self._feedback.setText(message)
        self._feedback.setVisible(True)

    def _clear_field(self) -> None:
        # ``setReadOnly`` also drops the widget's undo/redo history, so Ctrl+Z in a
        # stale prompt can never bring a typed secret back onto the screen.
        self._field.blockSignals(True)
        self._field.setReadOnly(True)
        self._field.clear()
        self._field.blockSignals(False)
        if self._submit is not None:
            self._submit.setEnabled(False)

    @staticmethod
    def _expiry_text(challenge: ChallengeView) -> str:
        budget = max(0, int(round(challenge.expires_at - challenge.created_at)))
        return (
            f"This entry expires {budget} seconds after the receiver requested it. "
            "Retry with a new PIN or password if it has expired."
        )


class ConfirmStopDialog(_DecisionDialog):
    """Stop-before-switch confirmation; nothing is stopped without an explicit yes."""

    def __init__(self, next_mode: Mode, parent: QWidget | None = None) -> None:
        if not isinstance(next_mode, Mode):
            raise TypeError("ConfirmStopDialog requires a Mode")
        super().__init__("Stop and switch mode", "confirmStopDialog", parent)
        self._confirmed = False
        label = _MODE_LABELS[next_mode]
        self._body(
            f"Switching this receiver to {label} requires stopping the current session "
            "first."
        )
        self._body(
            "Stopping removes everything this session owns: the stream, audio control "
            "and any virtual output. The new mode starts only after cleanup is "
            "confirmed, so Mirror and Virtual display never run at the same time for "
            "one receiver."
        )
        self._button_row(
            confirm_text="Stop and switch",
            confirm_name="confirmStopButton",
            confirm_slot=self._confirm,
            cancel_text="Keep current session",
            cancel_name="keepSessionButton",
            confirm_is_default=False,
        )

    def confirmed(self) -> bool:
        """Whether the user chose Stop; the default answer keeps the session."""
        return self._confirmed

    def _confirm(self) -> None:
        self._confirmed = True
        self.accept()

    def reject(self) -> None:  # noqa: D102 - Qt override
        self._confirmed = False
        super().reject()


class ResolutionDialog(_DecisionDialog):
    """Explicit output-size decision; the choice is never inferred from a guess."""

    def __init__(self, choices: tuple[Size, ...], parent: QWidget | None = None) -> None:
        super().__init__("Choose output size", "resolutionDialog", parent)
        for choice in choices:
            if not isinstance(choice, Size):
                raise TypeError("ResolutionDialog choices must be Size values")
        self._decision: Size | None = None
        self._body(
            "The receiver did not provide a reliable output size, so this decision is "
            "yours. Choose the size to create for this receiver."
        )
        self._body(
            "The desktop layout may change temporarily while the virtual output is "
            "created, and it is restored only when that is safe."
        )

        self._combo = QComboBox(self)
        self._combo.setObjectName("resolutionChoice")
        self._combo.setAccessibleName("Output size")
        self._combo.setToolTip("Choose the size of the virtual output for this receiver")
        for choice in choices:
            self._combo.addItem(f"{choice.width}x{choice.height}", choice)
        if len(choices) > 1:
            self._combo.setCurrentIndex(0)
        self._layout.addWidget(self._combo)

        confirm = self._button_row(
            confirm_text="Use this size",
            confirm_name="confirmResolutionButton",
            confirm_slot=self._confirm,
            cancel_text="Cancel",
            cancel_name="cancelResolutionButton",
        )
        confirm.setEnabled(bool(choices))

    def decision(self) -> Size | None:
        """The explicitly confirmed size, or ``None`` while undecided."""
        return self._decision

    def _confirm(self) -> None:
        chosen = self._combo.currentData()
        if not isinstance(chosen, Size):
            return
        self._decision = chosen
        self.accept()

    def reject(self) -> None:  # noqa: D102 - Qt override
        self._decision = None
        super().reject()


class MirrorResolutionSettingsDialog(QDialog):
    """Edit the app-wide Mirror maximum for a later application launch."""

    save_requested = Signal(object)

    def __init__(
        self,
        mirror_max_resolution: Size | None,
        parent: QWidget | None = None,
        *,
        load_error: str | None = None,
    ) -> None:
        super().__init__(parent)
        if mirror_max_resolution is not None and type(mirror_max_resolution) is not Size:
            raise TypeError("mirror_max_resolution must be a Size or None")
        self.setObjectName("mirrorResolutionSettingsDialog")
        self.setWindowTitle("Settings")
        self.setModal(True)
        self.setMinimumWidth(420)

        self._automatic = QRadioButton("Automatic", self)
        self._automatic.setObjectName("automaticResolutionRadio")
        self._automatic.setAccessibleName("Automatic Mirror maximum")
        self._custom = QRadioButton("Set a maximum", self)
        self._custom.setObjectName("customResolutionRadio")
        self._custom.setAccessibleName("Set a custom Mirror maximum")
        self._mode_group = QButtonGroup(self)
        self._mode_group.setExclusive(True)
        self._mode_group.addButton(self._automatic)
        self._mode_group.addButton(self._custom)

        self._width = QSpinBox(self)
        self._width.setObjectName("maximumWidthSpinBox")
        self._width.setAccessibleName("Maximum width in pixels")
        self._height = QSpinBox(self)
        self._height.setObjectName("maximumHeightSpinBox")
        self._height.setAccessibleName("Maximum height in pixels")
        for field in (self._width, self._height):
            field.setRange(2, 16384)
            field.setSingleStep(2)
            field.setSuffix(" px")
        self._width.setValue(mirror_max_resolution.width if mirror_max_resolution else 1920)
        self._height.setValue(mirror_max_resolution.height if mirror_max_resolution else 1080)
        self._automatic.setChecked(mirror_max_resolution is None)
        self._custom.setChecked(mirror_max_resolution is not None)

        self._error = QLabel(self)
        self._error.setObjectName("settingsErrorLabel")
        self._error.setWordWrap(True)
        self._error.setStyleSheet("color: #b00020;")
        self._error.setVisible(False)
        if load_error is not None:
            self.show_error(load_error)

        self._save = QPushButton("Save", self)
        self._save.setObjectName("saveSettingsButton")
        self._save.setAccessibleName("Save Mirror maximum settings")
        self._save.setDefault(True)
        self._save.clicked.connect(self._request_save)
        self._build_layout()

    def show_error(self, message: str) -> None:
        if not isinstance(message, str):
            raise TypeError("settings error must be text")
        self._error.setText(message)
        self._error.setVisible(bool(message))

    def _request_save(self) -> None:
        if self._automatic.isChecked():
            self._error.clear()
            self._error.setVisible(False)
            self.save_requested.emit(None)
            return
        try:
            maximum = Size(width=self._width.value(), height=self._height.value())
            MirrorVideoPolicy(max_size=maximum)
        except (TypeError, ValueError):
            self.show_error("Enter even width and height values from 2 to 16384 pixels.")
            return
        self._error.clear()
        self._error.setVisible(False)
        self.save_requested.emit(maximum)

    def _build_layout(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 12, 16, 12)
        layout.setSpacing(8)
        heading = QLabel("Mirror video", self)
        heading.setObjectName("settingsSectionHeading")
        font = heading.font()
        font.setBold(True)
        heading.setFont(font)
        layout.addWidget(heading)
        layout.addWidget(QLabel(
            "Limit the encoded Mirror canvas across this app instance.", self,
        ))
        layout.addWidget(self._automatic)
        layout.addWidget(QLabel("Use receiver negotiation", self))
        layout.addWidget(self._custom)

        form = QFormLayout()
        form.addRow("Width", self._width)
        form.addRow("Height", self._height)
        layout.addLayout(form)
        layout.addWidget(QLabel(
            "Each dimension must be even and between 2 and 16384 pixels.", self,
        ))
        layout.addWidget(QLabel(
            "Restart AirPlay Linux to apply a changed value. An explicit "
            "--mirror-max-resolution launch value takes priority.",
            self,
        ))
        layout.addWidget(self._error)

        buttons = QHBoxLayout()
        buttons.addStretch(1)
        cancel = QPushButton("Cancel", self)
        cancel.setObjectName("cancelSettingsButton")
        cancel.setAccessibleName("Cancel Mirror settings")
        cancel.clicked.connect(self.reject)
        buttons.addWidget(cancel)
        buttons.addWidget(self._save)
        layout.addLayout(buttons)

        self._automatic.toggled.connect(self._update_fields)
        self._custom.toggled.connect(self._update_fields)
        self._update_fields()

    def _update_fields(self, *_args: object) -> None:
        enabled = self._custom.isChecked()
        self._width.setEnabled(enabled)
        self._height.setEnabled(enabled)


class OrphanDialog(_DecisionDialog):
    """Ownership evidence for a recovered output, with Keep as the safe default."""

    def __init__(self, item: RecoveryItem, parent: QWidget | None = None) -> None:
        if not isinstance(item, RecoveryItem):
            raise TypeError("OrphanDialog requires a RecoveryItem")
        super().__init__("Orphan output found", "orphanDialog", parent)
        self._item = item
        self._confirmed = False
        record = item.record

        self._body(
            "This output is not confirmed as owned by this session and is never "
            "removed automatically. Check the evidence below, then remove it or keep "
            "it; removing it is your explicit decision."
        )

        evidence = [
            f"Connector: {record.connector or 'unknown connector'}",
            f"Output ID: {record.output_id or 'unknown output'}",
            f"Owner: {record.owner_uuid}",
            f"Receiver: {record.receiver_id}",
            f"Requested size: {record.requested_size.width}x{record.requested_size.height}",
            f"Observed size: "
            + (
                f"{record.observed_size.width}x{record.observed_size.height}"
                if record.observed_size is not None
                else "not observed"
            ),
            _helper_text(item),
            f"Reservation stage: {record.stage}",
        ]
        for line in evidence:
            entry = self._body(line)
            entry.setObjectName("orphanEvidence")

        self._button_row(
            confirm_text="Remove output",
            confirm_name="confirmOrphanButton",
            confirm_slot=self._confirm,
            cancel_text="Keep output",
            cancel_name="keepOrphanButton",
            confirm_is_default=False,
        )

    def confirmed(self) -> bool:
        """Whether the user explicitly confirmed removing the orphan output."""
        return self._confirmed

    def _confirm(self) -> None:
        self._confirmed = True
        self.accept()

    def reject(self) -> None:  # noqa: D102 - Qt override
        self._confirmed = False
        super().reject()


def _helper_text(item: RecoveryItem) -> str:
    helper = item.record.helper
    if helper is None:
        return "Helper: no recorded helper process; nothing to stop for this output"
    handle = item.handle
    if handle is not None and handle.helper == helper:
        return (
            f"Helper: pid {helper.pid}, start ticks {helper.start_ticks} "
            "(exact process identity recorded)"
        )
    return f"Helper: pid {helper.pid}, start ticks {helper.start_ticks}"


__all__ = [
    "ConfirmStopDialog",
    "OrphanDialog",
    "PairingAnswer",
    "PairingDialog",
    "ResolutionDialog",
]
