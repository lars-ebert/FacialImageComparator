"""Gemeinsame Bildnavigation und Regionsbaum."""

from copy import deepcopy
from functools import partial
from math import dist

from PySide6.QtCore import QSignalBlocker, Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QHBoxLayout, QInputDialog, QLabel, QMenu, QSplitter, QToolButton, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget,
)

from .alignment import common_reference, eye_angle
from .ui_material import ROLES, active_region, region_identity, render_crop_picture
from .ui_text import T

NODE = Qt.ItemDataRole.UserRole


class Workspace:
    def setup_workspace(self):
        self.editing = False
        self.edit_role = "trace"
        self.loupe_role = None
        self._detail_serial = 0
        self._last_view = {}
        self._pair_keys = {}
        self._pair_bookmarks = {}
        self._tree_key = None
        self._tree_stamp = None
        self.synchronizers = []

        page = QWidget()
        layout = QVBoxLayout(page)
        commands = QHBoxLayout()
        self.edit_toggle = self.make_toggle("Bearbeiten", "edit_images", self.set_editing)
        commands.addWidget(self.edit_toggle)
        commands.addWidget(self.make_synchronizer())
        self.guides_toggle = self.make_toggle(T["alignment_guides"], "alignment_guides", self.change_alignment_guides)
        self.guides_toggle.setToolTip(T["alignment_guides_help"])
        commands.addWidget(self.guides_toggle)
        self.tree_toggle = self.make_toggle("Regionsbaum", "toggle_regions", lambda value: self.tree.setVisible(value))
        commands.addWidget(self.tree_toggle)
        self.alignment_status = QLabel()
        commands.addWidget(self.alignment_status, 1)
        layout.addLayout(commands)

        self.tree = QTreeWidget()
        self.tree_toggle.setChecked(True)
        self.tree.setObjectName("region_tree")
        self.tree.setHeaderHidden(True)
        self.tree.setMinimumWidth(160)
        self.tree.itemClicked.connect(self.tree_clicked)
        self.tree.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.tree.customContextMenuRequested.connect(self.tree_menu)
        self.workspace_split = QSplitter()
        self.workspace_split.addWidget(self.tree)
        for pane in self.panes.values():
            self.workspace_split.addWidget(pane)
            pane.viewer.gesture.connect(partial(self.show_detail, pane))
            pane.viewer.edit_exit.connect(lambda: self.set_editing(False))
            pane.viewer.alignment.connect(partial(self.save_alignment, pane))
        self.workspace_split.setStretchFactor(1, 1)
        self.workspace_split.setStretchFactor(2, 1)
        self.workspace_split.setSizes([215, 560, 560])
        layout.addWidget(self.workspace_split, 1)
        return page

    def connect_image_pairs(self):
        self.image_pairs = {
            "preparation": {key: pane.viewer for key, pane in self.panes.items()},
            "findings": {key: pane.picture for key, pane in self.findings_page.panes.items()},
        }
        for page, views in self.image_pairs.items():
            for role, view in views.items():
                view.navigation.connect(partial(self.navigate_pair, page, role))
                view.navigation_done.connect(partial(self.store_navigation, page, role))
                view.picture_changed.connect(partial(self.configure_pair, page))
                view.viewport_changed.connect(partial(self.update_pair, page))
                view.fit_requested.connect(partial(self.fit_pair, page, role))
                view.activated.connect(partial(self._last_view.__setitem__, page, role))

    def make_toggle(self, title, name, action):
        button = QToolButton()
        button.setCheckable(True)
        button.setText(title)
        button.setObjectName(name)
        button.toggled.connect(action)
        return button

    def make_synchronizer(self):
        button = self.make_toggle("Synchronisieren", "synchronize_images", self.change_synchronization)
        self.synchronizers.append(button)
        return button

    def refresh_synchronization(self):
        enabled = bool(self.case and self.case.data["settings"].get("synchronized"))
        for button in self.synchronizers:
            with QSignalBlocker(button):
                button.setChecked(enabled)
                button.setEnabled(self.case is not None)

    def refresh_alignment_guides(self):
        enabled = bool(self.case and self.case.data["settings"].get("alignment_guides"))
        with QSignalBlocker(self.guides_toggle):
            self.guides_toggle.setChecked(enabled)
            self.guides_toggle.setEnabled(self.case is not None)
        for pane in self.panes.values():
            pane.viewer.show_alignment_guides(enabled)

    def change_alignment_guides(self, enabled):
        if self.case and not self._swapping:
            settings = {**self.case.data["settings"], "alignment_guides": enabled}
            self.case.update_case(settings=settings, action="alignment_guides")
            self.refresh_alignment_guides()

    def change_synchronization(self, enabled):
        if not self.case or self._swapping:
            return
        settings = deepcopy(self.case.data["settings"])
        settings["synchronized"] = enabled
        for page, views in self.image_pairs.items():
            role = self._last_view.get(page, "trace")
            view = views[role]
            saved = self.saved_bookmark(page, role)
            self._pair_bookmarks.pop(page, None)
            if enabled and self.can_link(page):
                if not view._fit and (view._navigation_timer.isActive() or saved and not saved.get("fit")):
                    self._pair_bookmarks[page] = view.bookmark()
                self.save_bookmarks(settings, page, ROLES, linked=True)
        self.case.update_case(settings=settings, action="synchronization")
        self.refresh_synchronization()
        for page in self.image_pairs:
            self.update_pair(page)

    def view_context(self, page, role):
        if not self.case:
            return None, None
        if page == "preparation":
            pane = self.panes[role]
            return pane.frame_id, pane.face_id
        context = self.findings_page.panes[role].context or {}
        return (context.get("frame") or {}).get("id"), (context.get("region") or {}).get("face_id")

    def configure_pair(self, page):
        if not getattr(self, "image_pairs", None) or (page == "preparation" and self.loupe_role):
            return
        views = self.image_pairs[page]
        contexts = [self.view_context(page, role) for role in ROLES]
        data = self.case.data if self.case else {}
        points = [data.get("faces", {}).get(face, {}).get("alignment") for _, face in contexts]
        available = [view._image is not None for view in views.values()]
        reference = common_reference(*points) if all(available) else None
        basis = reference[0] if reference else "image"
        stamp = (contexts, basis, points, available, tuple((view._image_rect, view._transform) for view in views.values()))
        previous = self._pair_keys.get(page)
        if stamp == previous:
            return
        self._pair_keys[page] = stamp
        for index, view in enumerate(views.values()):
            if reference and page == "findings":
                _, length = reference[1][index]
                inverse, _ = view._transform.inverted()
                point = inverse.map(view._image_rect.center())
                view.set_reference((point.x(), point.y()), length)
            else:
                view.set_reference(*(reference[1][index] if reference else ()))
        if page == "preparation":
            self.alignment_status.setText(
                "Massstab Auge–Kinn" if reference and reference[0] == "chin" else
                "Massstab Augenabstand" if reference else "Relativer Massstab · Längste Bildkante")
        if self.linked_views(page):
            if previous is None or previous[:2] != stamp[:2] or not all(previous[3]):
                self._pair_bookmarks.pop(page, None)
                preferred = self._last_view.get(page, "trace")
                for role in (preferred, "reference" if preferred == "trace" else "trace"):
                    bookmark = self.saved_bookmark(page, role)
                    if bookmark and not bookmark.get("fit"):
                        self._pair_bookmarks[page] = bookmark
                        break
            self.update_pair(page)
            return
        common = self.fitted_bookmark(views) if reference else None
        for role, view in views.items():
            view.apply_bookmark(self.saved_bookmark(page, role) or common)

    def saved_bookmark(self, page, role):
        if not self.case:
            return None
        view = self.image_pairs[page][role]
        frame, face = self.view_context(page, role)
        entry = self.case.data["settings"].get("navigation", {}).get(page, {}).get(role, {})
        basis = self._pair_keys[page][1] if page in self._pair_keys else "image"
        if not frame or entry.get("frame") != frame or entry.get("face") != face:
            return None
        return view.compatible_bookmark(entry, basis)

    def can_link(self, page):
        return (all(view._image is not None for view in self.image_pairs[page].values())
                and not (page == "preparation" and self.loupe_role)
                and not (page == "findings" and self.findings_page.panes["reference"].isHidden()))

    def linked_views(self, page):
        if self.case and self.case.data["settings"].get("synchronized") and self.can_link(page):
            return self.image_pairs[page]
        return None

    @staticmethod
    def fitted_bookmark(views):
        left, right = [view.normalized_bounds() for view in views.values()]
        center = left.united(right).center()
        zoom = float("inf")
        for view, bounds in zip(views.values(), (left, right)):
            width = 2 * max(abs(bounds.left() - center.x()), abs(bounds.right() - center.x()))
            height = 2 * max(abs(bounds.top() - center.y()), abs(bounds.bottom() - center.y()))
            zoom = min(zoom, 0.96 * view.viewport().devicePixelRatioF() * min(
                max(1, view.viewport().width()) / width, max(1, view.viewport().height()) / height))
        return {"x": center.x(), "y": center.y(), "zoom": zoom}

    def update_pair(self, page):
        views = self.linked_views(page)
        if not views:
            for view in self.image_pairs[page].values():
                view.shared_zoom_limits = None
            return
        fitted = self.fitted_bookmark(views)
        low = fitted["zoom"] / 16
        high = max(fitted["zoom"], min(view.zoom_for_scale(32) for view in views.values()))
        bookmark = self._pair_bookmarks.get(page) or fitted
        for view in views.values():
            view.shared_zoom_limits = low, high
            view.apply_bookmark({**bookmark, "zoom": min(max(bookmark["zoom"], low), high)})

    def fit_pair(self, page, role):
        if page == "preparation" and self.loupe_role:
            return
        self._last_view[page] = role
        self._pair_bookmarks.pop(page, None)
        self.update_pair(page)

    def navigate_pair(self, page, role):
        self._last_view[page] = role
        if views := self.linked_views(page):
            bookmark = views[role].bookmark()
            self._pair_bookmarks[page] = bookmark
            other = "reference" if role == "trace" else "trace"
            views[other].apply_bookmark(bookmark)

    def store_navigation(self, page, role):
        if not self.case or self._swapping or (page == "preparation" and self.loupe_role):
            return
        settings = deepcopy(self.case.data["settings"])
        linked = bool(self.linked_views(page))
        self.save_bookmarks(settings, page, ROLES if linked else (role,), linked=linked)
        self.case.update_case(settings=settings, action="navigation")

    def save_bookmarks(self, settings, page, roles, *, linked):
        stored = settings.setdefault("navigation", {}).setdefault(page, {})
        views = self.image_pairs[page]
        basis = self._pair_keys[page][1] if page in self._pair_keys else "image"
        synchronized = self._pair_bookmarks.get(page) if linked else None
        shared = (synchronized or self.fitted_bookmark(views)) if linked else None
        for key in roles:
            frame, face = self.view_context(page, key)
            view = views[key]
            bookmark = shared or view.bookmark()
            if frame and bookmark:
                stored[key] = {**bookmark, "frame": frame, "face": face, "basis": basis,
                               "fit": not synchronized if linked else view._fit}

    def refresh_tree(self, *, force=False):
        data = self.case.data if self.case else {}
        stamp = (id(self.case), data.get("revision"))
        if stamp == self._tree_stamp and not force:
            return
        self._tree_stamp = stamp
        expanded = set()
        for key, item in getattr(self, "_nodes", {}).items():
            if item.isExpanded():
                expanded.add(key)
        self.tree.clear()
        self._nodes = {}
        hidden = data.get("settings", {}).get("hidden_regions", {})

        def insert(parent, key, caption, muted=False):
            node = QTreeWidgetItem(parent, [caption])
            node.setData(0, NODE, key)
            if muted:
                node.setForeground(0, QColor("#657789"))
            role, kind, identifier = key
            pane = self.panes[role]
            current = {"material": pane.material_id, "frame": pane.frame_id, "face": pane.face_id}
            node.setExpanded(parent is self.tree or key in expanded or
                             (identifier and kind in current and identifier == current[kind]))
            self._nodes[key] = node
            return node

        for role in ROLES:
            root = insert(self.tree, (role, "role", role), "Spurenmaterial" if role == "trace" else "Referenzmaterial")
            for material in data.get("materials", {}).values():
                if material["role"] != role:
                    continue
                media = insert(root, (role, "material", material["id"]), material["name"])
                for frame in data["frames"].values():
                    if frame["material_id"] != material["id"]:
                        continue
                    image = insert(media, (role, "frame", frame["id"]), self.frame_position(frame))
                    faces = [face for face in data["faces"].values() if face["frame_id"] == frame["id"]]
                    for index, face in enumerate([None, *faces]):
                        face_id = face["id"] if face else None
                        parent = image if face is None else insert(image, (role, "face", face_id), f"Gesicht {index}")
                        for definition in data["catalog"]["regions"]:
                            region = active_region(data, frame["id"], definition["id"], face_id)
                            if region is not None:
                                logical = region_identity(data, region)
                                node = insert(parent, (role, "region", logical),
                                              region.get("name") or definition["label"], bool(hidden.get(logical)))
                                node.setData(0, NODE + 1, region["id"])
                            elif self.panes[role].frame_id == frame["id"] and self.panes[role].face_id == face_id:
                                node = insert(parent, (role, "undetermined", f"{frame['id']}:{face_id}:{definition['id']}"),
                                              definition["label"] + " · unbestimmt", True)
                                node.setData(0, NODE + 2, (frame["id"], face_id, definition["id"]))
        self.mark_tree(self._tree_key)

    def mark_tree(self, key, *, remember=False):
        self._tree_key = key
        node = getattr(self, "_nodes", {}).get(key)
        if node is not None:
            self.tree.setCurrentItem(node)
            parent = node.parent()
            while parent:
                parent.setExpanded(True)
                parent = parent.parent()
            if remember and self.case:
                settings = deepcopy(self.case.data["settings"])
                settings["selected_node"] = list(key)
                region = self.panes[key[0]].region.currentData()
                settings.setdefault("selected_regions", {})[key[0]] = region
                self.case.update_case(settings=settings, action="selection")

    def tree_clicked(self, item, _column=0):
        if not self.case:
            return
        key = item.data(0, NODE)
        role, kind, identifier = key
        pane, data = self.panes[role], self.case.data
        region = data["regions"].get(item.data(0, NODE + 1))
        unresolved = item.data(0, NODE + 2)
        face = data["faces"].get(identifier) if kind == "face" else None
        frame = identifier if kind == "frame" else (unresolved[0] if unresolved else (region or face or {}).get("frame_id"))
        material = identifier if kind == "material" else data["frames"].get(frame, {}).get("material_id")
        if self.editing and role != self.edit_role:
            self.leave_detail()
            self.edit_role = role
        with QSignalBlocker(pane.source):
            if material and material != pane.material_id:
                pane.source.setCurrentIndex(pane.source.findData(material))
                self.change_material(pane, material, frame_id=frame)
            elif frame and frame != pane.frame_id:
                self.change_frame(pane, frame)
        if face:
            self.select_face(pane, face["id"])
        if region:
            if region.get("face_id") and pane.face_id != region["face_id"]:
                self.select_face(pane, region["face_id"])
            pane.region.setCurrentIndex(pane.region.findData(region["region_id"]))
            self.prepare_region_changed(pane)
        elif unresolved:
            if unresolved[1] and pane.face_id != unresolved[1]:
                self.select_face(pane, unresolved[1])
            pane.region.setCurrentIndex(pane.region.findData(unresolved[2]))
            self.prepare_region_changed(pane)
        self.mark_tree(key, remember=True)
        self.update_edit_geometry(pane)

    def tree_menu(self, point):
        item = self.tree.itemAt(point)
        if item is None or not self.case:
            return
        role, kind, key = item.data(0, NODE)
        self.tree_clicked(item)
        menu = QMenu(self)
        pane = self.panes[role]
        if kind == "region":
            menu.addAction("Umbenennen…", lambda: self.rename_region(pane))
            menu.addAction("Sichtbarkeit wechseln", lambda: self.toggle_region_visibility(key))
            menu.addAction("Entfernen", lambda: self.revise_region(pane, deleted=True))
        elif kind == "undetermined":
            menu.addAction("Manuell festlegen…", lambda: self.start_rectangle(pane, "region"))
        else:
            menu.addAction("Dateien hinzufügen…", lambda: self.select_files(role))
        menu.exec(self.tree.viewport().mapToGlobal(point))

    def rename_region(self, pane):
        row = self.case.data["regions"].get(pane.versions.currentData())
        if row:
            name, ok = QInputDialog.getText(self, "Region umbenennen", "Bezeichnung",
                                           text=row.get("name") or self.region(row["region_id"])["label"])
            if ok and name.strip():
                self.revise_region(pane, name=name.strip())

    def toggle_region_visibility(self, identifier):
        settings = deepcopy(self.case.data["settings"])
        hidden = settings.setdefault("hidden_regions", {})
        hidden[identifier] = not hidden.get(identifier)
        self.case.update_case(settings=settings, action="tree_visibility")
        self.refresh_tree()
        for pane in self.panes.values():
            self.render_material(pane)

    def set_editing(self, enabled):
        self.editing = bool(enabled and self.case)
        with QSignalBlocker(self.edit_toggle):
            self.edit_toggle.setChecked(self.editing)
        if not self.editing:
            self.leave_detail()
            for pane in self.panes.values():
                pane.draw_action = None
                pane.viewer.edit(None)
        else:
            self.update_edit_geometry(self.panes[self.edit_role])

    def update_edit_geometry(self, pane):
        if not self.editing or self.edit_role != pane.role:
            return
        row = self.case.data["regions"].get(pane.versions.currentData())
        geometry = (row.get("quad") or row.get("rect")) if row and not row.get("deleted") else None
        if pane.viewer._start is None and pane.viewer._mode not in {"polygon", "alignment"}:
            pane.viewer.edit("workspace", geometry)
        if geometry:
            self.show_detail(pane, geometry if row.get("quad") else [list(p.toTuple()) for p in pane.viewer.geometry_points(geometry)])

    def leave_detail(self, *, redraw=True):
        if self.loupe_role is None:
            return
        original = self.loupe_role
        self.loupe_role = None
        self._detail_serial += 1
        pane = self.panes[original]
        pane.heading.setText("Spurenmaterial" if original == "trace" else "Referenzmaterial")
        pane.source.setEnabled(True)
        pane.frames.setEnabled(True)
        pane.video_panel.setEnabled(True)
        pane.viewer._fit = True
        if redraw and pane.detail_picture:
            image, affine, dimensions, overlays = pane.detail_picture
            pane.viewer.set_picture(image, affine, dimensions, **overlays)
            if pane.detail_return:
                pane.viewer.apply_bookmark(pane.detail_return)
        pane.detail_picture = None
        if redraw and self.case:
            self.update_pair("preparation")
            self.render_material(pane)

    def show_detail(self, pane, geometry):
        if not self.editing or self.edit_role != pane.role or not pane.frame_id:
            return
        frame = self.case.data["frames"].get(pane.frame_id)
        if not frame:
            return
        if geometry is None:
            row = self.case.data["regions"].get(pane.versions.currentData())
            if not row or not row.get("rect"):
                self.leave_detail()
                return
            geometry = row.get("quad") or [list(p.toTuple()) for p in pane.viewer.geometry_points(row["rect"])]
        height = dist(geometry[0], geometry[3])
        width = dist(geometry[0], geometry[1])
        if min(width, height) < 2:
            return
        opposite = "reference" if pane.role == "trace" else "trace"
        other = self.panes[opposite]
        if self.loupe_role != opposite:
            other.detail_return = other.viewer.bookmark()
            other.detail_picture = other.viewer.presentation
            other.source.setEnabled(False)
            other.frames.setEnabled(False)
            other.video_panel.setEnabled(False)
        self.loupe_role = opposite
        self.update_pair("preparation")
        other.viewer.edit(None)
        region = self.region(pane.region.currentData())
        source_role = "Spurenmaterial" if pane.role == "trace" else "Referenzmaterial"
        other.heading.setText(f"Detailansicht aus {source_role} – {region['label'] if region else 'Auswahl'}")
        self._detail_serial += 1
        serial = self._detail_serial
        adjustments = {**pane.adjustments, "rotation": 0, "mirror": False}

        def install(image):
            if self.loupe_role == opposite and self._detail_serial == serial:
                other.viewer._fit = True
                other.viewer.set_picture(image)
        self.run_job(render_crop_picture, (self.path(frame["asset_id"]), adjustments, geometry),
                     done=install, key=("detail", opposite))

    def select_alignment(self, pane):
        if pane.face_id:
            self.edit_role = pane.role
            self.set_editing(True)
            pane.viewer.edit("alignment")
            self.message("Klicken Sie auf beide Augenmitten und das Kinn. Ohne Kinnpunkt mit Enter abschliessen.")

    def save_alignment(self, pane, points):
        if not self.case or not pane.face_id:
            return
        face = self.case.data["faces"][pane.face_id]
        alignment = {"eyes": points[:2], "method": "manual"}
        if len(points) > 2:
            alignment["chin"] = points[2]
        angle = eye_angle(alignment)
        if angle is None:
            self.message("Die Augenpositionen erlauben keine Ausrichtung.")
            return
        pane.native_token += 1
        self.case.put("faces", {**face, "alignment": alignment}, "alignment_points")
        pane.viewer.set_alignment_reference(alignment)
        pane.sliders["rotation"].setValue(round(-angle if pane.adjustments.get("mirror") else angle))
        self.commit_view(pane)
