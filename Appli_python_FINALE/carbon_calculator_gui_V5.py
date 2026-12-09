#!/usr/bin/env python3
"""Interface graphique pour le calculateur d'empreinte carbone (V5).

Nouveautés par rapport à la V4 :
  - plusieurs adresses (départ, étapes intermédiaires, arrivée) ;
  - carte interactive OpenStreetMap avec les adresses placées et l'itinéraire ;
  - détail des émissions par étape.

Dépendance : pip install tkintermapview
"""

import json
import threading
import urllib.error
import urllib.parse
import urllib.request
import tkinter as tk
from tkinter import ttk, messagebox

from carbon_calculator import calculate_emissions

try:
    import tkintermapview
except ImportError:  # géré dans main()
    tkintermapview = None

# ── Configuration ────────────────────────────────────────────────────────
ORS_API_KEY = "eyJvcmciOiI1YjNjZTM1OTc4NTExMTAwMDFjZjYyNDgiLCJpZCI6IjdiNWI4YjAxNGY5ZTRlNzQ5NDgxMjdkZDFjNDM5YTU1IiwiaCI6Im11cm11cjY0In0="
# L'ancienne adresse api.openrouteservice.org a été arrêtée (erreur HTTP 410) : on utilise api.heigit.org
ORS_URL = "https://api.heigit.org/openrouteservice/v2/directions/driving-hgv/geojson"
NOMINATIM_URL = "https://nominatim.openstreetmap.org/search"
USER_AGENT = "CarbonCalculatorApp/1.0"
MAX_STOPS = 50  # limite d'OpenRouteService pour une requête d'itinéraire

COLOR_START = "#2e7d32"
COLOR_MIDDLE = "#1565c0"
COLOR_END = "#c62828"


def short_label(label: str, n: int = 18) -> str:
    """Raccourcit une adresse pour l'affichage (première partie avant la virgule)."""
    first = label.split(",")[0].strip()
    return first if len(first) <= n else first[: n - 1] + "…"


class CarbonCalculatorApp:
    """Application GUI pour le calcul d'empreinte carbone avec carte et étapes multiples."""

    def __init__(self, root):
        self.root = root
        self.root.title("Calculateur d'Empreinte Carbone")
        self.root.geometry("1240x780")
        self.root.minsize(980, 640)
        self.root.configure(bg="#f0f0f0")

        self.style = ttk.Style()
        self.style.theme_use("clam")

        # État
        self.stops = []            # [{"label": str, "lat": float, "lon": float}, ...]
        self.markers = []
        self.route_path = None
        self.last_legs = None      # distances (km) par étape, après un calcul d'itinéraire
        self.last_total = None
        self.last_labels = None

        # Mise en page : panneau de gauche (contrôles) + carte à droite
        main = ttk.Frame(root, padding=8)
        main.grid(row=0, column=0, sticky="nsew")
        root.columnconfigure(0, weight=1)
        root.rowconfigure(0, weight=1)
        main.columnconfigure(1, weight=1)
        main.rowconfigure(0, weight=1)

        left = ttk.Frame(main)
        left.grid(row=0, column=0, sticky="ns", padx=(0, 10))
        right = ttk.Frame(main)
        right.grid(row=0, column=1, sticky="nsew")
        right.columnconfigure(0, weight=1)
        right.rowconfigure(0, weight=1)

        self._build_map(right)
        self._build_left_panel(left)

    # ── Construction de l'UI ─────────────────────────────────────────────
    def _build_map(self, parent):
        self.map_widget = tkintermapview.TkinterMapView(parent, corner_radius=0)
        self.map_widget.grid(row=0, column=0, sticky="nsew")
        self.map_widget.set_position(46.6, 2.5)  # centre de la France
        self.map_widget.set_zoom(5)
        self.map_widget.add_right_click_menu_command(
            label="📍 Ajouter une étape ici",
            command=self.add_stop_from_map,
            pass_coords=True,
        )

    def _build_left_panel(self, left):
        ttk.Label(left, text="Calculateur d'Empreinte Carbone",
                  font=("Helvetica", 15, "bold")).pack(anchor="w", pady=(0, 6))
        ttk.Separator(left, orient=tk.HORIZONTAL).pack(fill="x", pady=(0, 4))

        # ── Itinéraire ──
        ttk.Label(left, text="📍 Itinéraire (adresses dans l'ordre)",
                  font=("Helvetica", 11, "bold")).pack(anchor="w", pady=(4, 4))

        add_frame = ttk.Frame(left)
        add_frame.pack(fill="x")
        self.address_var = tk.StringVar()
        address_entry = ttk.Entry(add_frame, textvariable=self.address_var, width=34)
        address_entry.pack(side=tk.LEFT, fill="x", expand=True)
        address_entry.bind("<Return>", lambda e: self.add_stop_from_entry())
        self.add_btn = ttk.Button(add_frame, text="➕ Ajouter", command=self.add_stop_from_entry)
        self.add_btn.pack(side=tk.LEFT, padx=(6, 0))

        list_frame = ttk.Frame(left)
        list_frame.pack(fill="x", pady=(6, 0))
        self.stops_listbox = tk.Listbox(list_frame, height=7, activestyle="none",
                                        exportselection=False)
        self.stops_listbox.pack(side=tk.LEFT, fill="both", expand=True)
        self.stops_listbox.bind("<<ListboxSelect>>", self.on_stop_selected)
        lb_scroll = ttk.Scrollbar(list_frame, orient=tk.VERTICAL, command=self.stops_listbox.yview)
        lb_scroll.pack(side=tk.LEFT, fill="y")
        self.stops_listbox.config(yscrollcommand=lb_scroll.set)

        btn_col = ttk.Frame(list_frame)
        btn_col.pack(side=tk.LEFT, padx=(6, 0))
        ttk.Button(btn_col, text="▲", width=3, command=lambda: self.move_stop(-1)).pack(pady=1)
        ttk.Button(btn_col, text="▼", width=3, command=lambda: self.move_stop(1)).pack(pady=1)
        ttk.Button(btn_col, text="✖", width=3, command=self.remove_stop).pack(pady=1)

        self.route_status_var = tk.StringVar(value="Ajoutez au moins 2 adresses (ou clic droit sur la carte).")
        ttk.Label(left, textvariable=self.route_status_var, foreground="#555555",
                  font=("Helvetica", 9, "italic"), wraplength=440, justify="left"
                  ).pack(anchor="w", pady=(4, 2))

        ttk.Button(left, text="🔍 Obtenir la distance de l'itinéraire",
                   command=self.fetch_distance_async).pack(fill="x", pady=(2, 4))

        ttk.Separator(left, orient=tk.HORIZONTAL).pack(fill="x", pady=(4, 4))

        # ── Paramètres de calcul ──
        ttk.Label(left, text="🧮 Paramètres de calcul",
                  font=("Helvetica", 11, "bold")).pack(anchor="w", pady=(4, 4))

        form = ttk.Frame(left)
        form.pack(fill="x")
        form.columnconfigure(1, weight=1)

        # Poids + unité
        self.unit_var = tk.StringVar(value="kg")
        self.weight_label = ttk.Label(form, text="Poids (kg) :")
        self.weight_label.grid(row=0, column=0, sticky="w", pady=6)
        self.weight_var = tk.StringVar()
        weight_frame = ttk.Frame(form)
        weight_frame.grid(row=0, column=1, sticky="ew", padx=10)
        ttk.Entry(weight_frame, textvariable=self.weight_var, width=13).pack(
            side=tk.LEFT, fill="x", expand=True)
        unit_combo = ttk.Combobox(weight_frame, textvariable=self.unit_var,
                                  values=["kg", "t"], state="readonly", width=3)
        unit_combo.pack(side=tk.LEFT, padx=(6, 0))
        unit_combo.bind("<<ComboboxSelected>>", self.on_unit_changed)

        # Distance
        ttk.Label(form, text="Distance (km) :").grid(row=1, column=0, sticky="w", pady=6)
        self.distance_var = tk.StringVar()
        ttk.Entry(form, textvariable=self.distance_var, width=20).grid(
            row=1, column=1, sticky="ew", padx=10)

        # Facteur
        ttk.Label(form, text="Facteur (g CO2e/t.km) :").grid(row=2, column=0, sticky="w", pady=6)
        self.factor_choice_var = tk.StringVar(value="86 g")
        self.custom_factor_var = tk.StringVar()
        factor_options = ["86 g Marchandise diverse/longue distance", "183 g frigorifique",
                          "1099 g Express", "Personnalisé"]
        factor_combo = ttk.Combobox(form, textvariable=self.factor_choice_var,
                                    values=factor_options, state="readonly", width=18)
        factor_combo.grid(row=2, column=1, sticky="ew", padx=10)
        factor_combo.bind("<<ComboboxSelected>>", self.on_factor_choice_changed)

        ttk.Label(form, text="Valeur personnalisée :").grid(row=3, column=0, sticky="w", pady=6)
        self.custom_factor_entry = ttk.Entry(form, textvariable=self.custom_factor_var,
                                             width=20, state="disabled")
        self.custom_factor_entry.grid(row=3, column=1, sticky="ew", padx=10)

        # Boutons
        btns = ttk.Frame(left)
        btns.pack(fill="x", pady=12)
        ttk.Button(btns, text="Calculer", command=self.calculate).pack(side=tk.LEFT)
        ttk.Button(btns, text="Réinitialiser", command=self.reset).pack(side=tk.LEFT, padx=(10, 5))
        ttk.Button(btns, text="Vider le cache", command=self.clear_cache).pack(side=tk.LEFT, padx=5)

        # Résultat
        ttk.Label(left, text="Résultat :", font=("Helvetica", 12, "bold")).pack(anchor="w")
        res_frame = ttk.Frame(left)
        res_frame.pack(fill="both", expand=True, pady=(4, 0))
        self.result_text = tk.Text(res_frame, height=10, width=52, wrap=tk.WORD,
                                   bg="white", font=("Courier", 10))
        self.result_text.pack(side=tk.LEFT, fill="both", expand=True)
        scrollbar = ttk.Scrollbar(res_frame, orient=tk.VERTICAL, command=self.result_text.yview)
        scrollbar.pack(side=tk.LEFT, fill="y")
        self.result_text.config(yscrollcommand=scrollbar.set)

    # ── Gestion des étapes ───────────────────────────────────────────────
    def add_stop_from_entry(self):
        """Géocode l'adresse saisie puis l'ajoute à la liste et à la carte."""
        text = self.address_var.get().strip()
        if not text:
            return
        if len(self.stops) >= MAX_STOPS:
            messagebox.showerror("Erreur", f"Maximum {MAX_STOPS} adresses.")
            return
        self.route_status_var.set(f"⏳ Recherche de « {text} »…")
        self.add_btn.config(state="disabled")
        threading.Thread(target=self._geocode_thread, args=(text,), daemon=True).start()

    def _geocode_thread(self, text: str):
        """Appel Nominatim dans un thread secondaire."""
        try:
            params = urllib.parse.urlencode({"q": text, "format": "json", "limit": 1})
            req = urllib.request.Request(f"{NOMINATIM_URL}?{params}",
                                         headers={"User-Agent": USER_AGENT})
            with urllib.request.urlopen(req, timeout=10) as resp:
                data = json.loads(resp.read().decode())
            if not data:
                raise ValueError(f"Lieu introuvable : {text!r}")
            lat, lon = float(data[0]["lat"]), float(data[0]["lon"])
            self.root.after(0, self._on_geocoded, text, lat, lon)
        except Exception as e:
            self.root.after(0, self._on_geocode_error, text, str(e))

    def _on_geocoded(self, text: str, lat: float, lon: float):
        self.add_btn.config(state="normal")
        self.address_var.set("")
        self.stops.append({"label": text, "lat": lat, "lon": lon})
        self.refresh_stops()
        self.fit_map()
        self.route_status_var.set(f"✅ Ajouté : {text}")

    def _on_geocode_error(self, text: str, error_msg: str):
        self.add_btn.config(state="normal")
        self.route_status_var.set("❌ Adresse introuvable")
        messagebox.showerror(
            "Erreur de géolocalisation",
            f"Impossible de localiser « {text} » :\n{error_msg}\n\n"
            "Vérifiez l'adresse (ajoutez la ville ou le pays) et votre connexion internet.")

    def add_stop_from_map(self, coords):
        """Ajoute une étape à partir d'un clic droit sur la carte."""
        if len(self.stops) >= MAX_STOPS:
            messagebox.showerror("Erreur", f"Maximum {MAX_STOPS} adresses.")
            return
        lat, lon = coords
        self.stops.append({"label": f"{lat:.5f}, {lon:.5f}", "lat": lat, "lon": lon})
        self.refresh_stops()
        self.route_status_var.set("✅ Point ajouté depuis la carte")

    def remove_stop(self):
        sel = self.stops_listbox.curselection()
        if not sel:
            return
        del self.stops[sel[0]]
        self.refresh_stops()
        self.fit_map()

    def move_stop(self, delta: int):
        sel = self.stops_listbox.curselection()
        if not sel:
            return
        i, j = sel[0], sel[0] + delta
        if j < 0 or j >= len(self.stops):
            return
        self.stops[i], self.stops[j] = self.stops[j], self.stops[i]
        self.refresh_stops()
        self.stops_listbox.selection_set(j)

    def on_stop_selected(self, event=None):
        sel = self.stops_listbox.curselection()
        if sel:
            s = self.stops[sel[0]]
            self.map_widget.set_position(s["lat"], s["lon"])

    # ── Carte ────────────────────────────────────────────────────────────
    def refresh_stops(self):
        """Reconstruit la liste et les marqueurs ; l'ancien itinéraire devient obsolète."""
        self.clear_route()
        self.stops_listbox.delete(0, tk.END)
        self.map_widget.delete_all_marker()
        last = len(self.stops) - 1
        for i, s in enumerate(self.stops):
            self.stops_listbox.insert(tk.END, f"{i + 1}. {s['label']}")
            color = COLOR_START if i == 0 else (COLOR_END if i == last else COLOR_MIDDLE)
            self.map_widget.set_marker(
                s["lat"], s["lon"], text=f"{i + 1}. {short_label(s['label'])}",
                marker_color_circle="white", marker_color_outside=color)

    def clear_route(self):
        if self.route_path is not None:
            self.route_path.delete()
            self.route_path = None
        self.last_legs = self.last_total = self.last_labels = None

    def fit_map(self):
        """Cadre la carte sur toutes les adresses."""
        if not self.stops:
            return
        if len(self.stops) == 1:
            self.map_widget.set_position(self.stops[0]["lat"], self.stops[0]["lon"])
            self.map_widget.set_zoom(12)
            return
        lats = [s["lat"] for s in self.stops]
        lons = [s["lon"] for s in self.stops]
        pad_lat = max((max(lats) - min(lats)) * 0.1, 0.01)
        pad_lon = max((max(lons) - min(lons)) * 0.1, 0.01)
        self.map_widget.fit_bounding_box(
            (max(lats) + pad_lat, min(lons) - pad_lon),
            (min(lats) - pad_lat, max(lons) + pad_lon))

    # ── Itinéraire (OpenRouteService) ────────────────────────────────────
    def fetch_distance_async(self):
        if len(self.stops) < 2:
            messagebox.showerror("Erreur", "Veuillez ajouter au moins 2 adresses.")
            return
        self.route_status_var.set("⏳ Calcul de l'itinéraire…")
        threading.Thread(target=self._route_thread, args=(list(self.stops),), daemon=True).start()

    def _route_thread(self, stops):
        try:
            body = json.dumps({
                "coordinates": [[s["lon"], s["lat"]] for s in stops],
                "radiuses": [-1] * len(stops),  # pas de limite de rayon d'accroche à la route
                "units": "km",
            }).encode()
            req = urllib.request.Request(
                ORS_URL, data=body,
                headers={"Content-Type": "application/json",
                         "Accept": "application/geo+json, application/json",
                         "Authorization": ORS_API_KEY})
            with urllib.request.urlopen(req, timeout=30) as resp:
                result = json.loads(resp.read().decode())

            feature = result["features"][0]
            total = feature["properties"]["summary"]["distance"]
            legs = [seg["distance"] for seg in feature["properties"]["segments"]]
            path = [(c[1], c[0]) for c in feature["geometry"]["coordinates"]]  # (lat, lon)
            labels = [s["label"] for s in stops]
            self.root.after(0, self._on_route_received, total, legs, path, labels)

        except urllib.error.HTTPError as e:
            try:
                err = json.loads(e.read().decode()).get("error", "")
                msg = err.get("message", str(err)) if isinstance(err, dict) else str(err)
            except Exception:
                msg = ""
            hint = ""
            if e.code in (401, 403):
                hint = (" — clé API refusée : créez une clé gratuite sur "
                        "https://account.heigit.org et remplacez ORS_API_KEY")
            elif e.code == 410:
                hint = " — l'adresse de l'API n'existe plus, vérifiez ORS_URL"
            self.root.after(0, self._on_route_error, f"HTTP {e.code} {msg}{hint}".strip())
        except Exception as e:
            self.root.after(0, self._on_route_error, str(e))

    def _on_route_received(self, total, legs, path, labels):
        self.clear_route()
        self.last_total = round(total, 1)
        self.last_legs = legs
        self.last_labels = labels
        self.distance_var.set(str(self.last_total))
        if len(path) >= 2:
            self.route_path = self.map_widget.set_path(path, color="#1565c0", width=4)
        self.route_status_var.set(
            f"✅ Distance routière totale : {self.last_total} km ({len(labels)} adresses)")
        self.fit_map()

    def _on_route_error(self, error_msg: str):
        self.route_status_var.set("❌ Erreur lors du calcul")
        messagebox.showerror(
            "Erreur d'itinéraire",
            f"Impossible de calculer l'itinéraire :\n{error_msg}\n\n"
            "Vérifiez que les adresses sont accessibles en camion et votre connexion internet.")

    # ── Calcul des émissions ─────────────────────────────────────────────
    def calculate(self):
        try:
            weight_str = self.weight_var.get().strip().replace(',', '.')
            distance_str = self.distance_var.get().strip().replace(',', '.')
            if not weight_str or not distance_str:
                messagebox.showerror("Erreur", "Veuillez remplir le poids et la distance.")
                return

            weight_input = float(weight_str)
            weight_kg = weight_input * 1000.0 if self.unit_var.get() == 't' else weight_input
            distance_km = float(distance_str)

            selected_factor = self.factor_choice_var.get()
            if selected_factor == "Personnalisé":
                factor_str = self.custom_factor_var.get().strip().replace(',', '.')
                if not factor_str:
                    messagebox.showerror("Erreur", "Veuillez saisir un facteur personnalisé.")
                    return
                factor = float(factor_str)
            else:
                factor = float(selected_factor.split()[0])

            if weight_kg < 0 or distance_km < 0 or factor < 0:
                messagebox.showerror("Erreur", "Les valeurs doivent être positives.")
                return

            emissions_kg = calculate_emissions(weight_kg, distance_km, factor)
            emissions_g = emissions_kg * 1000
            weight_t = weight_kg / 1000.0

            if self.unit_var.get() == 't':
                weight_display = f"{weight_input:.3f} t"
                formula = f"{factor} g/t.km × {weight_input:.3f} t × {distance_km} km = {emissions_g:.0f} g CO2e"
            else:
                weight_display = f"{weight_input:.0f} kg ({weight_t:.3f} t)"
                formula = f"{factor} g/t.km × {weight_t:.3f} t × {distance_km} km = {emissions_g:.0f} g CO2e"

            result_text = (
                f"Résultat : {emissions_kg:.2f} kg CO2e\n\n"
                f"Entrée : {weight_display}\n"
                f"Formule : {formula}"
            )

            # Détail par étape, uniquement si la distance correspond à l'itinéraire calculé
            if (self.last_legs and self.last_total is not None
                    and abs(distance_km - self.last_total) < 0.05):
                lines = ["", "", "Détail par étape :"]
                for i, leg_km in enumerate(self.last_legs):
                    a = short_label(self.last_labels[i], 12)
                    b = short_label(self.last_labels[i + 1], 12)
                    leg_kg = calculate_emissions(weight_kg, leg_km, factor)
                    lines.append(f"{i + 1}. {a} → {b}\n   {leg_km:.1f} km · {leg_kg:.2f} kg CO2e")
                result_text += "\n".join(lines)

            self._set_result(result_text)

        except ValueError:
            messagebox.showerror(
                "Erreur",
                "Entrée invalide. Veuillez entrer des nombres valides.\n"
                "Utilisez '.' ou ',' pour les décimales.")
        except Exception as e:
            messagebox.showerror("Erreur", f"Une erreur s'est produite : {e}")

    def _set_result(self, text: str):
        self.result_text.config(state=tk.NORMAL)
        self.result_text.delete(1.0, tk.END)
        self.result_text.insert(1.0, text)
        self.result_text.config(state=tk.DISABLED)

    # ── Divers ───────────────────────────────────────────────────────────
    def on_factor_choice_changed(self, event=None):
        if self.factor_choice_var.get() == "Personnalisé":
            self.custom_factor_entry.config(state="normal")
        else:
            self.custom_factor_entry.config(state="disabled")
            self.custom_factor_var.set("")

    def on_unit_changed(self, event=None):
        self.weight_label.config(text="Poids (t) :" if self.unit_var.get() == 't' else "Poids (kg) :")

    def reset(self):
        """Réinitialise tous les champs, la liste d'adresses et la carte."""
        self.address_var.set("")
        self.stops.clear()
        self.refresh_stops()
        self.map_widget.set_position(46.6, 2.5)
        self.map_widget.set_zoom(5)
        self.route_status_var.set("Ajoutez au moins 2 adresses (ou clic droit sur la carte).")
        self.weight_var.set("")
        self.distance_var.set("")
        self.factor_choice_var.set("86 g")
        self.custom_factor_var.set("")
        self.custom_factor_entry.config(state="disabled")
        self.unit_var.set("kg")
        self.weight_label.config(text="Poids (kg) :")
        self._set_result("")

    def clear_cache(self):
        """Vide la zone de résultat."""
        self._set_result("")


def main():
    root = tk.Tk()
    if tkintermapview is None:
        messagebox.showerror(
            "Module manquant",
            "Le module 'tkintermapview' est requis pour la carte.\n\n"
            "Installez-le avec :\n    pip install tkintermapview")
        return
    CarbonCalculatorApp(root)
    root.mainloop()


if __name__ == "__main__":
    main()
