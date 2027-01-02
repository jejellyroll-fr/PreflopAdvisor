#!/usr/bin/env python3

import logging
import sqlite3
from collections.abc import Callable
from copy import deepcopy
from typing import Any

from PySide6.QtCore import QByteArray, QRect, QSettings, Qt
from PySide6.QtGui import QCloseEvent, QShowEvent
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QProgressDialog,
    QPushButton,
    QSizePolicy,
    QSplitter,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from . import sqlite_store
from .analytics_panel import AnalyticsPanel
from .card_art import load_deck
from .card_selector import CardSelector
from .config_store import LayeredConfig, user_config_path
from .config_tab import ConfigTab
from .errors import PreflopAdvisorError
from .hand_review import NodeMatcher, ReviewedDecision, ReviewedTrainingSource
from .hand_review_panel import HandReviewPanel
from .history import TrainingHistory, default_path
from .import_dialog import ImportWizard
from .node_explorer_panel import NodeExplorerPanel
from .outputframe import OutputFrame
from .paths import package_file
from .position_selector import PositionSelector
from .randomizer import RandomButton
from .settings import ConfigSource, Settings, normalize
from .simulation_catalog import candidates_of, catalog_of, read_profiles
from .simulation_catalog_panel import CatalogPanel
from .strategy import Node, node_identity
from .strategy_generation import PinnedGeneration
from .table_skin import load_skin
from .trainer import Spot
from .trainer_panel import TrainerPanel
from .tree_reader import TreeReader
from .tree_selector import TreeSelector

logger = logging.getLogger(__name__)

#: Identifies the settings store. QSettings writes nothing anywhere until these are set on
#: the application, so both entry points declare them.
SETTINGS_ORGANIZATION = "PreflopAdvisor"
SETTINGS_APPLICATION = "PreflopAdvisor"

#: Where the window remembers its size and the position of its divider. Read through
#: QSettings, which writes wherever the platform keeps application settings.
GEOMETRY_KEY = "window/geometry"
SPLITTER_KEY = "window/splitter"

#: Opening size, when nothing has been remembered yet. Wide rather than tall: the results
#: are a table, the card grid is four rows, and the screens this runs on are short. The
#: width is what a nine-handed overview needs: eleven columns of 112, which is the
#: narrowest a cell can be without cutting the numbers in it. The height is what its ten
#: rows need. Both are trimmed to the screen, so a 1366x768 laptop opens to what it has
#: and a larger display opens to a table that fits whole.
DEFAULT_WINDOW_SIZE = (1400, 1040)
#: Taken off the screen's usable height for the window's own title bar, which
#: availableGeometry does not account for.
WINDOW_CHROME_ALLOWANCE = 40
#: Opening split, band over table. The band is sized to hold the card grid and no more;
#: everything else belongs to the results, which is what runs out of room on a seven-
#: handed tree.
DEFAULT_SPLIT = (300, 390)


class DatabaseProgress:
    """Shows how far the build of a tree's lookup database has got.

    The build runs on the calling thread and reports once per range file, so the dialog
    is pumped by hand: left to the event loop it would only paint once the build it is
    meant to cover had finished.
    """

    def __init__(self, folder: str, total: int, parent: QWidget | None = None) -> None:
        self.heading = f"Building the lookup database for:\n{folder}"
        self.dialog = QProgressDialog(self.heading, "", 0, max(total, 1), parent)
        # No cancel button: a half-built database is not published anyway. Qt takes a
        # null button to mean exactly that; its stub only admits a real one.
        self.dialog.setCancelButton(None)  # type: ignore[arg-type]
        self.dialog.setWindowTitle("Preflop Advisor")
        self.dialog.setWindowModality(Qt.WindowModality.ApplicationModal)
        self.dialog.setMinimumDuration(0)
        self.update(0, total)

    def update(self, done: int, total: int) -> None:
        self.dialog.setMaximum(max(total, 1))
        self.dialog.setValue(done)
        self.dialog.setLabelText(f"{self.heading}\n{done} / {total} range files")
        QApplication.processEvents()

    def close(self) -> None:
        self.dialog.close()


def build_progress(folder: str, total: int) -> DatabaseProgress:
    """Progress dialog for a database build, parented to whatever window is up."""
    return DatabaseProgress(folder, total, QApplication.activeWindow())


class MainWindow(QMainWindow):
    def __init__(self, history_path: str | None = None) -> None:
        """Build the window.

        :param history_path: Where to keep the training history. Left out, it is opened
            beside the user's configuration, which is where a history belongs to whoever
            is training rather than to any one simulation. Given, it is used as it is --
            which is how a test, or a second profile, keeps its answers to itself.
        """
        super().__init__()
        self.configs = LayeredConfig(package_file("config.ini"))
        #: What has been answered on this machine, or ``None`` when there is nowhere to
        #: keep it. Opened before any tab exists, because the trainer is handed it.
        self.history = self.open_history(history_path)

        self.setWindowTitle("Preflop Advisor based on Monker")

        # Building a tree's lookup database can take minutes, and it happens the first
        # time that tree is read. Registered here rather than in the store so that layer
        # keeps no dependency on a toolkit, and stays silent under tests and scripts.
        #
        # The dialog finds its parent when it is built, rather than closing over this
        # window: the store keeps the factory for the life of the process, and a window
        # captured here would be reached again long after Qt had destroyed it.
        sqlite_store.set_progress_factory(build_progress)

        # Components emit while they are still being constructed, so the first
        # notifications arrive before every component exists. Refuse to refresh until the
        # window is fully assembled.
        self._ready = False
        self._divider_placed = False

        # Initialize main widgets
        central_widget = QWidget()
        main_layout = QGridLayout()
        main_layout.setSpacing(5)  # Reduce overall spacing
        main_layout.setContentsMargins(10, 10, 10, 10)  # Margins around the layout
        central_widget.setLayout(main_layout)
        self.setCentralWidget(central_widget)

        # Frames for input and output
        self.input_frame = QGroupBox("Input")
        self.output_frame = QGroupBox("Output")
        self.input_layout = QVBoxLayout()
        self.output_layout = QVBoxLayout()
        self.input_frame.setLayout(self.input_layout)
        self.output_frame.setLayout(self.output_layout)

        # Load settings for each component
        card_selector_settings = self._get_section_config("CardSelector")
        tree_selector_settings = self._get_section_config("TreeSelector")
        position_selector_settings = self._get_section_config("PositionSelector")
        output_settings = self._get_section_config("Output")
        tree_reader_settings = self._get_section_config("TreeReader")

        # Initialize components. Each one exposes a Qt signal; they are connected below,
        # once every component exists, rather than passing callbacks into constructors.
        self.position_selector = PositionSelector(self.input_frame, position_selector_settings)
        self.card_selector = CardSelector(card_selector_settings)
        self.tree_selector = TreeSelector(
            self,
            tree_selector_settings,
            self.configs.section("TreeInfos"),
            self.configs.section("TreeToolTips"),
        )
        self.rand_button = RandomButton(self.input_frame, position_selector_settings)
        self.output = OutputFrame(self.output_frame, output_settings, tree_reader_settings)

        self.card_selector.handChanged.connect(self.on_selection_changed)
        self.position_selector.positionChanged.connect(self.on_selection_changed)
        self.tree_selector.treeChanged.connect(self.on_selection_changed)
        # A roll only changes which action is highlighted, so it re-renders the existing
        # results rather than re-reading the ranges.
        self.rand_button.rollChanged.connect(self.output.set_roll)

        # Assemble layouts
        self.assemble_layouts()

        # Input and output are separated by a handle rather than by fixed proportions:
        # how much room the results deserve against the card grid depends on the screen,
        # and on whether the tree is heads-up or six-handed.
        self.splitter = QSplitter(Qt.Orientation.Vertical)
        self.splitter.addWidget(self.input_frame)
        self.splitter.addWidget(self.output_frame)
        self.splitter.setChildrenCollapsible(False)
        # Every pixel past the opening height goes to the results. The band is as tall as
        # the card grid needs and no taller; the table is what benefits from more room.
        # Dragging the handle still overrides this, and where it is left is remembered.
        self.splitter.setStretchFactor(0, 0)
        self.splitter.setStretchFactor(1, 1)

        # The advisor and the trainer are two ways of using the same tree, so they share
        # the window and the selector rather than each carrying their own.
        self.advisor = QWidget()
        advisor_layout = QVBoxLayout(self.advisor)
        advisor_layout.setContentsMargins(0, 0, 0, 0)
        advisor_layout.addWidget(self.splitter)

        self.trainer = TrainerPanel(
            self.tree_selector.get_tree_infos,
            tree_reader_settings,
            output_settings,
            history=self.history,
        )

        # The explorer walks the same tree the trainer drills: it reads a node, and asks
        # the trainer for that exact decision, which is the one way to reach the lines the
        # spot catalogue cannot name.
        self.explorer = NodeExplorerPanel(self.tree_selector.get_tree_infos, tree_reader_settings)
        self.explorer.trainRequested.connect(self.train_node)

        # The review reads every configured simulation at once rather than the selected one:
        # a real hand played six-handed has to be compared against the six-handed tree, and
        # the one on screen may be another game entirely. The rake profiles are read on every
        # load, so the one just declared in the Simulations tab is in effect for the next
        # document without the review knowing anything happened.
        self.review = HandReviewPanel(
            lambda: self.tree_selector.trees,
            tree_reader_settings,
            lambda: read_profiles(self.configs.section("RakeProfiles")),
        )
        self.review.trainRequested.connect(self.train_spots)
        self.review.replayRequested.connect(self.replay_exact_decision)

        # The dashboard reads the selected tree the way the Explorer does, one bounded survey
        # of it, and reads the history the way the trainer writes it. Both handoffs are the
        # same two the other panels make: a node to walk, and decisions to drill.
        self.analytics = AnalyticsPanel(
            self.tree_selector.get_tree_infos,
            tree_reader_settings,
            history=self.history,
            matcher_source=self.opportunity_matcher,
        )
        self.analytics.trainRequested.connect(self.train_spots)
        self.analytics.trainPublicationRequested.connect(self.train_published_spots)
        self.analytics.openRequested.connect(self.open_node)
        self.analytics.openPublicationRequested.connect(self.open_published_node)

        # The catalog screen edits what a user declares about their own simulations -- rake,
        # room aliases, cash or tournament -- which is what decides whether a real hand may be
        # compared against them. A save is a configuration change, so the window redraws.
        self.simulations = CatalogPanel(
            self.configs,
            lambda: self.tree_selector.trees,
            tree_reader_settings,
            output_configs=output_settings,
            history=self.history,
        )
        self.simulations.catalogChanged.connect(self.on_configuration_changed)

        # The configuration tab edits the user layer of the config and, on save, asks the
        # window to redraw with the new values and rebuild the sim list if it changed.
        self.config_tab = ConfigTab(self.configs)
        self.config_tab.configChanged.connect(self.on_config_tab_saved)
        self._appearance = self.configs.section("Appearance")
        self._nonappearance = self.nonappearance_config()
        self.apply_appearance()

        self.tabs = QTabWidget()
        self.tabs.addTab(self.advisor, "Advisor")
        self.tabs.addTab(self.trainer, "Trainer")
        self.tabs.addTab(self.explorer, "Explorer")
        self.tabs.addTab(self.review, "Review Hands")
        self.tabs.addTab(self.analytics, "Analytics")
        self.tabs.addTab(self.simulations, "Simulations")
        self.tabs.addTab(self.config_tab, "Configuration")
        main_layout.addWidget(self.tabs, 0, 0)

        # Set here rather than by the caller: both entry points get the same window, and
        # __main__ used to show it at whatever the layout demanded -- which was its
        # minimum, and portrait. No minimum is imposed on top: the layout's own floor is
        # the honest one, and it moves with the fonts the platform actually renders.
        self.resize(*self.opening_size())
        self.restore_layout()

        # Every component exists: allow refreshes and render the default selection. The
        # catalog is read here rather than left to the first configuration change: the tab is
        # on screen from the start, and one that claimed no simulation was configured until
        # somebody saved a setting would be wrong about the folder the user just imported.
        self._ready = True
        self.simulations.refresh()
        self.update_output_frame()

    def opportunity_matcher(self) -> Callable[[], NodeMatcher]:
        """Snapshot GUI configuration and return a worker-safe matcher builder."""
        trees = deepcopy(self.tree_selector.trees)
        configs = deepcopy(self._get_section_config("TreeReader"))
        profiles = read_profiles(self.configs.section("RakeProfiles"))

        def build_matcher() -> NodeMatcher:
            candidates = candidates_of(trees, configs)
            catalog = catalog_of(candidates, profiles=profiles)
            return NodeMatcher(candidates, catalog=catalog)

        return build_matcher

    def open_history(self, path: str | None = None) -> TrainingHistory | None:
        """Open the training history, or run without one.

        A configuration directory that cannot be written, a database left by a newer
        build: neither is a reason to refuse to start. The trainer then remembers nothing,
        which is exactly what it did before there was a history at all, and nothing in the
        session depends on it.
        """
        history = TrainingHistory(path or default_path(user_config_path().parent))
        try:
            history.open()
        except (OSError, sqlite3.Error) as error:
            logger.warning("No training history at %s (%s); answers will not be remembered", history.path, error)
            return None
        logger.info("Training history open: %s", history.path)
        return history

    @staticmethod
    def section_label(text: str, size: int = 14, bold: bool = False) -> QLabel:
        """A caption above one of the input sections."""
        label = QLabel(text)
        label.setAlignment(Qt.AlignmentFlag.AlignLeft)
        weight = "font-weight: bold; " if bold else ""
        label.setStyleSheet(f"font-size: {size}px; {weight}padding: 5px;")
        return label

    @staticmethod
    def section(label: QLabel, widget: QWidget) -> QVBoxLayout:
        """One captioned control, as a column of its own."""
        column = QVBoxLayout()
        column.setContentsMargins(0, 0, 0, 0)
        column.addWidget(label)
        column.addWidget(widget)
        return column

    def assemble_layouts(self) -> None:
        """Input as a band across the top, results underneath.

        The results are the wide thing: a seven-handed overview is nine columns, and a
        column cannot go under 112 pixels without the numbers in it being cut. Beside a
        card grid that needs 740 of its own, nine columns do not fit on any ordinary
        screen; across the whole window they fit on a laptop.
        """
        self.input_frame.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self.output_frame.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)

        cards = QVBoxLayout()
        cards.setContentsMargins(0, 0, 0, 0)
        cards.addWidget(self.section_label("Choose your hand:", size=16, bold=True))
        cards.addWidget(self.card_selector)

        # Tree, roll and position stand beside the cards rather than under them: the band
        # is as tall as the card grid either way, and that height is taken from the table.
        controls = QVBoxLayout()
        controls.setSpacing(4)
        controls.addLayout(self.section(self.section_label("Select a game tree:"), self.tree_selector))
        self.import_button = QPushButton("Import a simulation...")
        self.import_button.setToolTip(
            "Add a simulation of your own. The folder is inspected first, and only what it\n"
            "cannot say -- stack depth, ante, unrecognised action codes -- is asked for."
        )
        self.import_button.clicked.connect(self.import_simulation)
        controls.addWidget(self.import_button)
        controls.addLayout(self.section(self.section_label("Randomize:"), self.rand_button))
        controls.addLayout(self.section(self.section_label("Choose your position:"), self.position_selector))
        controls.addStretch(1)

        band = QHBoxLayout()
        band.setSpacing(16)
        band.addLayout(cards, stretch=1)
        band.addLayout(controls)
        self.input_layout.addLayout(band)

        # Add the output component
        self.output_layout.addWidget(self.output)

    def on_selection_changed(self, _: object = None) -> None:
        """Slot for the component signals, which each carry a payload we do not need."""
        self.update_output_frame()

    def train_node(self, spot: object, _source: object = None) -> None:
        """Drill one decision the Explorer or the hand review asked for.

        Explorer drills do not carry source-hand provenance.
        """
        if not isinstance(spot, Spot):  # pragma: no cover - the signal only ever carries one
            return
        provider = self.explorer.explorer.provider if self.explorer.explorer is not None else None
        generation = getattr(provider, "generation", None)
        if isinstance(generation, PinnedGeneration):
            self.trainer.train_spot(spot, reviewed_source=ReviewedTrainingSource((), generation.identity))
        else:
            self.trainer.train_spot(spot)
        self.tabs.setCurrentWidget(self.trainer)

    def train_published_spots(self, spots: list[Spot], identity: str) -> None:
        """Keep an Analytics queue bound to the publication that supplied its nodes."""
        self.train_spots(spots, provenance=ReviewedTrainingSource((), identity))

    def open_review(self, path: str) -> None:
        """Show the Review Hands tab with the document at *path* loaded.

        What ``--review`` does, so another application -- fpdb-3's replayer -- can hand a
        document over by starting the app on it. A file that cannot be read is reported in
        the panel, as a document picked by hand would be: the window still opens.
        """
        self.tabs.setCurrentWidget(self.review)
        self.review.load(path)

    def open_node(self, node: object) -> None:
        """Walk one exact decision in the Explorer, from wherever it was found.

        The dashboard and the review screen find decisions the spot catalogue cannot name, so
        what they hand over is a node rather than a family: the Explorer opens on that line,
        expanding it action by action, and a node the selected tree does not hold is reported
        instead of being shown as the nearest thing to it.
        """
        if not isinstance(node, Node):  # pragma: no cover - the signal only ever carries one
            return
        self.tabs.setCurrentWidget(self.explorer)
        if not self.explorer.reveal(node):
            self.report_error(f"The selected tree holds no decision at {node_identity(node)}.")

    def open_published_node(self, node: object, tree: object) -> None:
        """Open the exact publication used by the Analytics survey."""
        if not isinstance(node, Node) or not isinstance(tree, dict):
            return
        self.tabs.setCurrentWidget(self.explorer)
        if not self.explorer.reveal(node, tree_override=tree):
            self.report_error(f"The surveyed publication holds no decision at {node_identity(node)}.")

    def train_spots(self, spots: object, simulation: str = "", provenance: object = None) -> None:
        """Drill one decision the review asked for, or several in turn.

        One spot is pinned to its node -- the session then says which decision it is drilling
        -- and several become one session over all of them, which is what "train my mistakes"
        is: the worst decisions in turn, each asked with whatever hands its node holds, so
        the real hand is one instance of the decision rather than the question repeated.

        :param simulation: The simulation the decisions were matched against, which the
            window moves to before drilling. A spot resolved against whichever tree happened
            to be selected would be read from a solution that never played this hand.
        """
        if not isinstance(spots, list) or not all(isinstance(spot, Spot) for spot in spots):
            return  # pragma: no cover - the signal only ever carries the panel's own spots
        if simulation and not self.tree_selector.select(simulation):
            # It was configured when the document was read and is not now: drilling these
            # nodes against the tree on screen would report another solution's strategy.
            self.trainer.spot_label.setText(
                f"{simulation} is not configured any more, so these nodes cannot be drilled."
            )
            self.tabs.setCurrentWidget(self.trainer)
            return
        reviewed_source = provenance if isinstance(provenance, ReviewedTrainingSource) else None
        source_ids = list(reviewed_source.source_ids) if reviewed_source else []
        if reviewed_source is None and isinstance(provenance, list):
            source_ids = provenance
        if len(spots) == 1:
            source_id = source_ids[0] if source_ids and isinstance(source_ids[0], str) else None
            self.trainer.train_spot(spots[0], source_decision_id=source_id, reviewed_source=reviewed_source)
        else:
            self.trainer.train_spots(spots, source_decision_ids=source_ids, reviewed_source=reviewed_source)
        self.tabs.setCurrentWidget(self.trainer)

    def replay_exact_decision(self, reviewed: ReviewedDecision, simulation: str = "") -> None:
        """Send one reviewed source decision to the trainer without resampling it."""
        if simulation and not self.tree_selector.select(simulation):
            self.trainer.spot_label.setText(
                f"{simulation} is not configured any more, so this decision cannot be replayed."
            )
            self.tabs.setCurrentWidget(self.trainer)
            return
        if not self.trainer.replay_decision(reviewed):
            self.tabs.setCurrentWidget(self.trainer)
            return
        self.tabs.setCurrentWidget(self.trainer)

    def import_simulation(self) -> None:
        """Bring in a simulation of the user's own, then select it.

        The wizard writes into the user's configuration layer, so the selector has to be
        rebuilt from it -- and the new simulation selected, since an import that leaves
        the previous tree on screen looks like it did nothing.
        """
        wizard = ImportWizard(self.configs, self)
        if wizard.exec() != QDialog.DialogCode.Accepted or wizard.imported_key is None:
            return
        self.on_configuration_changed()
        # Compared without case: the configuration is read through ConfigParser, which
        # lower-cases every key, while the key the importer just minted is capitalised.
        imported = str(wizard.imported_key).lower()
        index = next(
            (
                position
                for position, tree in enumerate(self.tree_selector.trees)
                if str(tree["table_key"]).lower() == imported
            ),
            None,
        )
        if index is not None:
            self.tree_selector.dropdown.setCurrentIndex(index)
        self.statusBar().showMessage(f"Imported {wizard.imported_key}.", 10000)

    def nonappearance_config(self) -> dict[str, dict[str, str | None]]:
        values = {name: self.configs.section(name) for name in self.configs.sections() if name != "Appearance"}
        # The existing Configuration editors canonicalize boolean case and whitespace
        # around tree fields on every save. These are not changes to a simulation.
        choices = values.get("TreeSelector", {})
        if choices.get("tooltips") is not None:
            choices["tooltips"] = str(choices["tooltips"]).lower()
        trees = values.get("TreeInfos", {})
        for key in self.configs.tree_keys():
            value = trees.get(key)
            if value is not None:
                trees[key] = ",".join(part.strip() for part in value.split(",", 4))
        return values

    def apply_appearance(self) -> None:
        self._appearance = self.configs.section("Appearance")
        deck = load_deck(self.configs.get("Appearance", "DeckFolder", "") or "")
        skin = load_skin(self.configs.get("Appearance", "SkinFolder", "") or "")
        self.trainer.table.set_skin(skin)
        self.explorer.table.set_skin(skin)
        mode = self.configs.get("Appearance", "ChipDisplay", "pot") or "pot"
        self.trainer.table.set_chip_mode(mode)
        self.explorer.table.set_chip_mode(mode)
        self.trainer.table.set_deck(deck)
        self.explorer.table.set_deck(deck)
        self.output.set_deck(deck)

    def on_config_tab_saved(self) -> None:
        path_changed = self.configs.section("Appearance") != self._appearance
        only_appearance = path_changed and self.nonappearance_config() == self._nonappearance
        self.apply_appearance()
        if not only_appearance:
            self.on_configuration_changed()

    def on_configuration_changed(self) -> None:
        """A setting was saved in the Configuration tab.

        The sim list and its tooltips are re-read straight away (the selector rebuilds),
        while every scalar that feeds the grid -- chip convention, EV mode, sizings, ante --
        takes effect on the next render, which is this call. Cache and database settings
        apply to the next sim load, which is also covered here.
        """
        self._nonappearance = self.nonappearance_config()
        self.tree_selector.refresh_trees(self.configs.section("TreeInfos"), self.configs.section("TreeToolTips"))
        # A survey is remembered by the folder it read, and a saved setting can change what
        # that folder means -- another stack, another kind, another column mapping. Forgotten
        # here so the next opening of the tab reads it as it is now.
        self.analytics.forget()
        # And the catalog is re-read for the same reason: an import or a saved profile changes
        # what each simulation is, and a list still showing the old rake would be the one
        # screen a user checks before trusting a review.
        self.simulations.refresh()
        self.update_output_frame()

    def update_output_frame(self) -> None:
        """Update the interface based on selections."""
        if not self._ready:
            return

        tree_infos = self.tree_selector.get_tree_infos()
        if not tree_infos:
            return

        # Adapt card count and active positions based on tree
        self.update_card_and_position_selector(tree_infos)

        position = self.position_selector.get_position()
        hand = self.card_selector.get_selected_hand()
        if not self.hand_matches_game(hand, tree_infos["game"]):
            return

        try:
            self.output.update_output_frame(hand, position, tree_infos)
        except PreflopAdvisorError as error:
            # Configuration and range-folder problems are the user's to fix, so they
            # belong on screen rather than swallowed into stdout.
            self.report_error(str(error))
        except OSError as error:
            self.report_error(f"Could not read the range files: {error}")

    @staticmethod
    def hand_matches_game(hand: str, game: str) -> bool:
        """Whether a selected hand has the right number of cards for the game."""
        expected = {"NL": 4, "PLO": 8, "PLO8": 8, "PLO5": 10}.get(game)
        return expected is not None and len(hand) == expected

    # ------------------------------------------------------------------
    # Window layout, remembered between sessions
    # ------------------------------------------------------------------

    def usable_screen(self) -> QRect | None:
        """The area of the display this window is on, or the primary one before it has one.

        ``QWidget.screen()`` rather than the primary screen: on a machine with a laptop
        panel and a monitor beside it, sizing against the larger of the two puts a window
        on the smaller one that does not fit it.
        """
        screen = self.screen() or QApplication.primaryScreen()
        return None if screen is None else screen.availableGeometry()

    def opening_size(self) -> tuple[int, int]:
        """The size to open at, trimmed to the screen showing the window.

        A fixed size cannot serve both machines this runs on: at the height a seven-handed
        overview needs, the window would not fit a 1366x768 laptop, and at the height that
        fits one, a 1080p display would open showing four rows of a table it has room for
        twice over.

        :return: ``(width, height)``, never larger than the usable screen.
        """
        available = self.usable_screen()
        if available is None:
            return DEFAULT_WINDOW_SIZE
        return (
            min(DEFAULT_WINDOW_SIZE[0], available.width()),
            min(DEFAULT_WINDOW_SIZE[1], available.height() - WINDOW_CHROME_ALLOWANCE),
        )

    def fit_to_screen(self) -> None:
        """Shrink the window if it is larger than the display it ended up on.

        Covers what sizing at construction cannot: a window that opens on a second, smaller
        display, and a geometry remembered from a monitor that has since been unplugged --
        restored whole onto a laptop panel that cannot show it.
        """
        available = self.usable_screen()
        if available is None:
            return
        width = min(self.width(), available.width())
        height = min(self.height(), available.height() - WINDOW_CHROME_ALLOWANCE)
        if (width, height) != (self.width(), self.height()):
            logger.debug("Trimming the window to its screen: %dx%d", width, height)
            self.resize(width, height)

    def showEvent(self, event: QShowEvent) -> None:
        super().showEvent(event)
        self.fit_to_screen()
        # The divider is placed once the window has a real size. Set before that, its
        # sizes are proportions of a page that has not been laid out, and Qt rescales
        # them: the band then drifted with the window instead of holding still.
        if not self._divider_placed:
            self._divider_placed = True
            self.place_divider()

    def restore_layout(self) -> None:
        """Put the window and its divider back where they were left.

        Nothing is imposed when there is nothing stored: the window keeps the size the
        caller gave it, and the splitter its stretch factors.
        """
        settings = QSettings()
        # Checked rather than trusted: these come back as whatever the settings file
        # holds, which is a file a user can edit.
        geometry = settings.value(GEOMETRY_KEY)
        if isinstance(geometry, QByteArray):
            self.restoreGeometry(geometry)
        self.place_divider()

    def place_divider(self) -> None:
        """Put the divider where it was left, or where it opens."""
        divider = QSettings().value(SPLITTER_KEY)
        if isinstance(divider, QByteArray):
            self.splitter.restoreState(divider)
        else:
            # Left to itself the splitter follows the size each side asks for, and the
            # card grid asks for a lot.
            self.splitter.setSizes(list(DEFAULT_SPLIT))

    def save_layout(self) -> None:
        """Record where the window and its divider ended up.

        A window that was never shown has no layout worth keeping: its divider still holds
        the proportions of a page that was never laid out, and saving those means the next
        launch opens on them.
        """
        if not self._divider_placed:
            return
        settings = QSettings()
        settings.setValue(GEOMETRY_KEY, self.saveGeometry())
        settings.setValue(SPLITTER_KEY, self.splitter.saveState())

    def closeEvent(self, event: QCloseEvent) -> None:
        self.save_layout()
        self.analytics.stop_background_job()
        self.review.stop_background_job()
        # Closed rather than left to the process: an answer written as the window goes
        # away would otherwise be lost with the interpreter, and the connection is ours.
        if self.history is not None:
            self.history.close()
        super().closeEvent(event)

    def report_error(self, message: str) -> None:
        """Surface a problem to the user instead of failing silently."""
        logger.error(message)
        self.statusBar().showMessage(message, 10000)

    def update_card_and_position_selector(self, tree_infos: dict[str, Any]) -> None:
        """Adapt card count and active positions based on the selected tree."""
        num_players = tree_infos["plrs"]
        game = tree_infos["game"]

        if game in ["PLO", "PLO8"]:
            self.card_selector.set_num_cards(4)
        elif game in ["NL"]:
            self.card_selector.set_num_cards(2)
        elif game in ["PLO5"]:
            self.card_selector.set_num_cards(5)
        # The seats come from the reader, which is where a table size may override the
        # names, rather than being guessed a second time here.
        seats = TreeReader.seats_for(
            normalize(self._get_section_config("TreeReader")),
            num_players,
            [seat.strip() for seat in self._get_section_config("TreeReader")["Positions"].split(",")],
        )
        self.position_selector.update_active_positions(seats[:num_players])

    def _get_section_config(self, section: str) -> ConfigSource:
        """Helper to retrieve a configuration section.

        Returns the merged section (user overrides over the preset) when the
        preset declares one, otherwise a dict of built-in defaults for the few
        sections a fresh checkout may lack. Wrapped in :class:`Settings` so the
        CamelCase keys the components look up are matched case-insensitively,
        exactly as the old ``ConfigParser`` section did.
        """
        if section in self.configs.sections():
            return Settings(self.configs.section(section))
        return self.fallback_section(section)

    @staticmethod
    def fallback_section(section: str) -> dict[str, str]:
        """Built-in defaults for a section absent from the shipped configuration.

        Used when a fresh checkout lacks one of the optional sections; the values are the
        same as the packaged ``config.ini`` so behaviour is identical either way.
        """
        default_configs = {
            "CardSelector": {
                "NumCards": "4",
                "ButtonPad": "5",
            },
            "PositionSelector": {
                "PositionList": "X,UTG,UTG1,MP,LJ,HJ,CO,BU,SB,BB",
                "PositionInactive": "",
                "ButtonHeight": "30",
                "ButtonWidth": "40",
                "ButtonPad": "10",
                "FontSize": "14",
                "Font": "Helvetica",
                "DefaultPosition": "0",
            },
            "TreeSelector": {
                "FontSize": "12",
                "Font": "Arial",
                "DefaultTree": "0",
            },
            "TreeReader": {
                # Six-handed here, seven-handed in its own entry, for the same reason the
                # packaged configuration splits them: trimming the seven-name list down to
                # six drops UTG and keeps the hijack, and the ranges would then be read
                # under the wrong seat names.
                "Positions": "BB,SB,BU,CO,MP,UTG",
                "Positions7": "BB,SB,BU,CO,HJ,MP,UTG",
                "Positions8": "BB,SB,BU,CO,HJ,LJ,MP,UTG",
                "Positions9": "BB,SB,BU,CO,HJ,LJ,MP,UTG1,UTG",
            },
        }
        return default_configs.get(section, {})


if __name__ == "__main__":
    app = QApplication([])
    app.setOrganizationName(SETTINGS_ORGANIZATION)
    app.setApplicationName(SETTINGS_APPLICATION)
    window = MainWindow()
    window.show()
    app.exec()
