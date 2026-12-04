"""
algorithms/routing.py

Recorrido completo de una wave.

El recorrido sale de la posición del picker (o, si no se indica, de una
celda de pasillo adyacente a la zona de despacho), pasa por una celda de
recogida de cada producto de la wave y termina descargando en las zonas de
despacho. Cada tramo entre dos paradas es un camino mínimo en el grafo
dirigido del warehouse, calculado con BFS o con A*.

Descarga: las zonas de despacho no se vacían. El picker va a la zona más
cercana que tenga lugar, deja los ítems que entran y, si le sobra carga,
sigue hasta la siguiente zona más cercana con lugar, y así hasta dejar todo.

Estrategias implementadas (qué parada se visita después):
    "cercania" (A) : siempre la parada pendiente más cercana (greedy de
                     vecino más cercano). Un BFS hacia TODAS las paradas
                     pendientes a la vez la encuentra en una sola búsqueda,
                     porque el primer destino que toca BFS es el más cercano.
                     Para no dejar paradas atrás en un pasillo de sentido
                     único, antes se descartan las celdas de recogida que
                     obligarían a un rodeo (ver _pickup_cells_sin_dejar_atras).
    "orden"    (B) : las paradas en el orden en que aparecen los pedidos.

Métricas de cada recorrido:
    distancia_total    : movimientos del picker. Como cada arista cuesta 1,
                         coincide con aristas_recorridas.
    aristas_recorridas : aristas del camino completo (con repeticiones).
    nodos_visitados    : celdas distintas por las que pasa el picker.
    nodos_expandidos   : nodos que sacó de la cola el algoritmo de búsqueda
                         sumando todos los tramos (costo del algoritmo).
    tiempo_ms          : tiempo de cálculo del recorrido.
    tiempo_recogida    : ticks que el picker pasa quieto recogiendo: en cada
                         parada, 1 tick base + Product.costo_altura() del
                         producto más alto (los de la misma celda se recogen
                         en la misma subida). Es la misma cuenta que hace la
                         simulación.
    tiempo_estimado    : distancia_total + tiempo_recogida (ticks totales
                         del recorrido, sin contar esperas por otros pickers).
"""

import time

from algorithms.graph import Graph, bfs_to_any, astar_to_any, bfs_distances
from algorithms.pathfinding import adjacent_aisle_cells, pickup_cells, manhattan

from models.order import OrderItem
from models.warehouse import DispatchZone, Warehouse
from models.wave import Wave


ESTRATEGIAS = ("cercania", "orden")
BUSCADORES = ("bfs", "astar")


# ===========================================================================
# 1. Resultado de un recorrido
# ===========================================================================

class RouteResult:
    """
    Recorrido calculado para una wave y sus métricas.

    Atributos:
        estrategia         (str)   : "orden" o "cercania".
        buscador           (str)   : "bfs" o "astar".
        path               (list)  : Celdas (x, y) del recorrido completo, en orden.
        paradas            (list)  : [(celda_de_recogida, [product_id, ...]), ...]
                                     en el orden en que se recogen.
        descargas          (list)  : [(celda, zone_id, [product_id, ...]), ...]
                                     en el orden en que se descargan.
        distancia_total    (int)
        aristas_recorridas (int)
        nodos_visitados    (int)
        nodos_expandidos   (int)
        tiempo_ms          (float)
        tiempo_recogida    (int)   : Ticks quieto recogiendo (incluye la altura).
        tiempo_estimado    (int)   : distancia_total + tiempo_recogida.
    """

    def __init__(
        self,
        estrategia: str,
        buscador: str,
        path: list[tuple[int, int]],
        paradas: list[tuple[tuple[int, int], list[str]]],
        descargas: list[tuple[tuple[int, int], str, list[str]]],
        nodos_expandidos: int,
        tiempo_ms: float,
        tiempo_recogida: int = 0,
    ):
        self.estrategia = estrategia
        self.buscador = buscador
        self.path = path
        self.paradas = paradas
        self.descargas = descargas
        self.aristas_recorridas = len(path) - 1
        self.distancia_total = self.aristas_recorridas
        self.nodos_visitados = len(set(path))   # set() elimina las celdas repetidas
        self.nodos_expandidos = nodos_expandidos
        self.tiempo_ms = tiempo_ms
        self.tiempo_recogida = tiempo_recogida
        self.tiempo_estimado = self.distancia_total + tiempo_recogida

    def metrics(self) -> dict:
        """Métricas del recorrido, listas para mostrar o comparar (§10)."""
        return {
            "estrategia": self.estrategia,
            "buscador": self.buscador,
            "distancia_total": self.distancia_total,
            "aristas_recorridas": self.aristas_recorridas,
            "nodos_visitados": self.nodos_visitados,
            "nodos_expandidos": self.nodos_expandidos,
            "tiempo_ms": round(self.tiempo_ms, 3),
            "tiempo_recogida": self.tiempo_recogida,
            "tiempo_estimado": self.tiempo_estimado,
        }

    def to_dict(self) -> dict:
        """Serializa el recorrido completo (métricas, camino y paradas)."""
        datos = self.metrics()

        camino = []
        for celda in self.path:
            camino.append([celda[0], celda[1]])
        datos["path"] = camino

        paradas = []
        for celda, product_ids in self.paradas:
            paradas.append({
                "celda": [celda[0], celda[1]],
                "productos": list(product_ids),
            })
        datos["paradas"] = paradas

        descargas = []
        for celda, zone_id, product_ids in self.descargas:
            descargas.append({
                "celda": [celda[0], celda[1]],
                "zona": zone_id,
                "productos": list(product_ids),
            })
        datos["descargas"] = descargas

        return datos

    def __repr__(self) -> str:
        return (
            f"RouteResult({self.estrategia}/{self.buscador}, "
            f"distancia={self.distancia_total}, nodos_visitados={self.nodos_visitados}, "
            f"nodos_expandidos={self.nodos_expandidos}, tiempo={self.tiempo_ms:.2f}ms)"
        )


# ===========================================================================
# 2. Zona de despacho
# ===========================================================================

def outbound_dispatch_zones(warehouse: Warehouse) -> list[DispatchZone]:
    """
    Zonas de despacho habilitadas para expedición (puerta OUTBOUND o AMBOS).
    Si el warehouse solo tuviera zonas INBOUND, devuelve todas como fallback.
    """
    zones = list(warehouse.dispatch_zones)
    if not zones:
        return []
    door_tipos = {d.door_id: d.tipo for d in warehouse.doors}
    expedicion = [
        z for z in zones if door_tipos.get(z.puerta_id) in ("OUTBOUND", "AMBOS")
    ]
    return expedicion if expedicion else zones


def default_dispatch_zone(warehouse: Warehouse) -> DispatchZone:
    """
    Zona de despacho por defecto: la primera cuya puerta sea OUTBOUND o AMBOS
    (expedición); si no hay ninguna, la primera zona.

    Raises:
        ValueError: Si el warehouse no tiene zonas de despacho.
    """
    zones = outbound_dispatch_zones(warehouse)
    if len(zones) == 0:
        raise ValueError("El warehouse no tiene zonas de despacho.")
    return zones[0]


def _row_column_key(celda: tuple[int, int]) -> tuple[int, int]:
    """Clave para ordenar celdas por fila (y) y, dentro de la fila, por columna (x)."""
    x, y = celda
    return (y, x)


def dispatch_access_cells(
    zone: DispatchZone,
    warehouse: Warehouse,
    graph: Graph,
) -> list[tuple[int, int]]:
    """
    Celdas de pasillo pegadas (arriba, abajo, izquierda o derecha) a la zona
    de despacho, ordenadas por (y, x) para que siempre se elija la misma.

    Usa la misma regla de adyacencia que las celdas de recogida de un
    producto: cualquier vecina ortogonal que sea nodo del grafo.
    """
    celdas_zona = []
    for dx in range(zone.ancho):
        for dy in range(zone.alto):
            celdas_zona.append((zone.x + dx, zone.y + dy))

    celdas = adjacent_aisle_cells(celdas_zona, graph)
    celdas.sort(key=_row_column_key)
    return celdas


# ===========================================================================
# 3. Paradas de una wave
# ===========================================================================

class _Stop:
    """
    Parada del recorrido: una celda de rack con uno o más productos de la
    wave (productos apilados en distintas alturas z se recogen juntos).

    Atributos:
        rack_cell   : celda (x, y) del rack.
        product_ids : productos que se recogen en esta parada.
        pickup      : conjunto de celdas de pasillo desde donde se recogen.
    """

    def __init__(self, rack_cell: tuple[int, int], pickup: set[tuple[int, int]]):
        self.rack_cell = rack_cell
        self.product_ids = []
        self.pickup = pickup


def _wave_stops_from_items(
    items: list, warehouse: Warehouse, graph: Graph
) -> list[_Stop]:
    """
    Agrupa una lista de ítems por celda de rack y construye las paradas del
    recorrido. Acepta tanto el conjunto completo de ítems de una wave
    (wave.get_items()) como un subconjunto asignado a un picker en particular
    cuando varios pickers dividen el trabajo.

    Raises:
        ValueError: Si algún producto no tiene celda de recogida transitable.
    """
    paradas = {}    # celda del rack -> _Stop
    for item in items:
        product = item.product
        celda = (product.x, product.y)

        if celda not in paradas:
            pickup = set(pickup_cells(product, warehouse, graph))
            if len(pickup) == 0:
                raise ValueError(
                    f"El producto '{product.product_id}' no tiene ninguna celda "
                    f"de recogida transitable."
                )
            paradas[celda] = _Stop(celda, pickup)

        parada = paradas[celda]
        if product.product_id not in parada.product_ids:
            parada.product_ids.append(product.product_id)

    return list(paradas.values())


# ===========================================================================
# 4. Recorrido
# ===========================================================================

def _search(
    graph: Graph,
    source: tuple[int, int],
    targets: set[tuple[int, int]],
    buscador: str,
    stats: dict,
) -> tuple[list[tuple[int, int]], float, tuple[int, int] | None]:
    """Camino mínimo de source a cualquiera de targets con el buscador elegido."""
    if buscador == "bfs":
        return bfs_to_any(graph, source, targets, stats)
    return astar_to_any(graph, source, targets, manhattan, stats)


def _pickup_cells_sin_dejar_atras(
    pendientes: list[_Stop],
    warehouse: Warehouse,
) -> set[tuple[int, int]]:
    """
    Celdas de recogida que se pueden visitar sin dejar atrás una parada
    pendiente en un pasillo de sentido único.

    Una celda `c` queda bloqueada si hay otra parada pendiente que SOLO se
    puede recoger desde celdas más atrás que `c` en el mismo pasillo. Elegir
    `c` obligaría a salir del pasillo y volver a entrar (el rodeo largo),
    así que primero se sirve esa otra parada.

    Las celdas que no están en un pasillo declarado, o en uno de sentido
    AMBOS, nunca se bloquean: se puede volver a ellas sin dar la vuelta.

    Costo: O(m²) por paso, con m = celdas de recogida de las paradas
    pendientes (normalmente 1 o 2 por parada). Es despreciable frente al
    BFS de cada tramo, que recorre todo el grafo.
    """
    permitidas = set()

    for parada in pendientes:
        for celda in parada.pickup:
            pasillo = warehouse.aisle_at(celda)
            if pasillo is None or pasillo.sentido == "AMBOS":
                permitidas.add(celda)
                continue

            progreso = pasillo.progress(celda)
            bloqueada = False

            for otra in pendientes:
                if otra is parada:
                    continue

                atras = False
                adelante = False
                for otra_celda in otra.pickup:
                    otro_pasillo = warehouse.aisle_at(otra_celda)
                    if otro_pasillo is None or otro_pasillo.aisle_id != pasillo.aisle_id:
                        continue
                    otro_progreso = pasillo.progress(otra_celda)
                    if otro_progreso < progreso:
                        atras = True
                    elif otro_progreso > progreso:
                        adelante = True

                # Solo bloquea si esa parada no tiene ninguna celda más
                # adelante: si la tiene, se puede recoger después sin volver.
                if atras and not adelante:
                    bloqueada = True
                    break

            if not bloqueada:
                permitidas.add(celda)

    return permitidas


def _next_targets(
    pendientes: list[_Stop],
    estrategia: str,
    warehouse: Warehouse,
) -> set[tuple[int, int]]:
    """
    Celdas a las que puede ir el picker en el próximo tramo.
        "orden"    : solo las de la primera parada pendiente.
        "cercania" : las de todas las paradas pendientes, salvo las que
                     dejarían atrás otra parada en un pasillo de un solo
                     sentido.
    """
    if estrategia == "orden":
        return pendientes[0].pickup

    destinos = _pickup_cells_sin_dejar_atras(pendientes, warehouse)
    if len(destinos) == 0:
        # Red de seguridad: siempre hay al menos una celda sin bloquear
        # (la de menor progreso de cada pasillo), pero si algo raro pasa
        # preferimos no quedarnos sin destinos.
        for parada in pendientes:
            destinos.update(parada.pickup)
    return destinos


def _served_stops(
    pendientes: list[_Stop],
    estrategia: str,
    celda: tuple[int, int],
) -> list[_Stop]:
    """
    Paradas que se completan al llegar a celda.
        "orden"    : la primera pendiente.
        "cercania" : todas las que se recogen desde esa celda (puede haber
                     más de una, por ejemplo dos racks enfrentados).
    """
    if estrategia == "orden":
        return [pendientes[0]]

    atendidas = []
    for parada in pendientes:
        if celda in parada.pickup:
            atendidas.append(parada)
    return atendidas


def _lightest_weight(items: list[OrderItem]) -> float:
    """Peso del ítem más liviano de la lista (la lista no puede estar vacía)."""
    minimo = items[0].total_weight
    for item in items:
        if item.total_weight < minimo:
            minimo = item.total_weight
    return minimo


def _zones_with_room(
    warehouse: Warehouse,
    graph: Graph,
    ocupado: dict[str, float],
    peso: float,
) -> dict[tuple[int, int], DispatchZone]:
    """
    Celdas de acceso de las zonas de expedición donde todavía entran `peso` kg,
    cada una con su zona: {celda: zona}.

    `ocupado` dice cuántos kg tiene cada zona (zone_id -> kg) contando lo
    que ya se descargó en este recorrido.
    """
    destinos = {}
    for zone in outbound_dispatch_zones(warehouse):
        if ocupado[zone.zone_id] + peso <= zone.peso_max_kg:
            for celda in dispatch_access_cells(zone, warehouse, graph):
                if celda not in destinos:
                    destinos[celda] = zone
    return destinos


def plan_unloading(
    warehouse: Warehouse,
    graph: Graph,
    inicio: tuple[int, int],
    carga: list[OrderItem],
    buscador: str = "bfs",
    stats: dict | None = None,
) -> tuple[list[tuple[int, int]], list[tuple[tuple[int, int], str, list[str]]]]:
    """
    Camino para descargar `carga` saliendo de `inicio`.

    Va a la zona más cercana donde entre al menos el ítem más liviano, deja
    ahí (en el orden de la carga) los ítems que entran y, si sobra algo,
    repite desde ahí con lo que quedó. No modifica las zonas: lleva la cuenta
    en el diccionario `ocupado`.

    La usa plan_route para la vuelta y la simulación cuando una zona se
    llenó mientras el picker caminaba.

    Returns:
        (path, descargas): path empieza en inicio; descargas es
        [(celda, zone_id, [product_id, ...]), ...].

    Raises:
        ValueError: Si ninguna zona tiene lugar o no se puede llegar a ellas.
    """
    if stats is None:
        stats = {"nodos_expandidos": 0}

    ocupado = {}    # zone_id -> kg, empieza con lo que ya tiene cada zona
    for z in warehouse.dispatch_zones:
        ocupado[z.zone_id] = z.peso_actual

    actual = tuple(inicio)
    path = [actual]
    descargas = []
    pendiente = list(carga)
    while len(pendiente) > 0:
        mas_liviano = _lightest_weight(pendiente)
        destinos = _zones_with_room(warehouse, graph, ocupado, mas_liviano)
        if len(destinos) == 0:
            raise ValueError(
                f"Ninguna zona de despacho tiene lugar para {mas_liviano:.2f} kg: "
                f"el picker no puede descargar lo que le queda."
            )

        tramo, distancia, llegada = _search(graph, actual, set(destinos), buscador, stats)
        if llegada is None:
            raise ValueError(
                f"Desde {actual} no se puede llegar a ninguna zona de despacho con "
                f"lugar respetando los sentidos de circulación."
            )
        for celda in tramo[1:]:
            path.append(celda)
        actual = llegada

        # Deja los ítems que entran en esa zona; el resto sigue en la carga.
        destino = destinos[llegada]
        dejados = []
        sobran = []
        for item in pendiente:
            if ocupado[destino.zone_id] + item.total_weight <= destino.peso_max_kg:
                ocupado[destino.zone_id] = ocupado[destino.zone_id] + item.total_weight
                dejados.append(item.product.product_id)
            else:
                sobran.append(item)
        descargas.append((llegada, destino.zone_id, dejados))
        pendiente = sobran

    return path, descargas


def plan_route(
    wave: Wave,
    warehouse: Warehouse,
    graph: Graph,
    estrategia: str = "cercania",
    buscador: str = "bfs",
    zone: DispatchZone | None = None,
    inicio: tuple[int, int] | None = None,
    items: list | None = None,
) -> RouteResult:
    """
    Calcula el recorrido de una wave: inicio -> productos -> zonas de despacho.

    No modifica la wave ni las zonas; para guardarlo usar wave.set_route(resultado.path).

    Args:
        wave       : Wave con al menos un ítem.
        warehouse  : Warehouse de la wave.
        graph      : Grafo dirigido construido con graph_builder.generate_graph.
        estrategia : "cercania" (A) o "orden" (B).
        buscador   : "bfs" o "astar".
        zone       : Zona de la que sale el picker si no se indica inicio.
                     Por defecto, default_dispatch_zone(warehouse).
        inicio     : Celda donde arranca el recorrido (normalmente la
                     posición actual del picker). Si es None, arranca al
                     lado de `zone`.
        items      : Lista de ítems a rutar. Si se especifica, se planifica
                     solo para esos ítems (ignorando el resto de la wave).
                     Útil cuando varios pickers dividen el trabajo de una
                     wave: cada picker pasa sus ítems asignados.
                     Si es None, se usan todos los ítems de la wave.

    Descarga: al terminar de recoger, el picker va a la zona más cercana
    donde entre al menos su ítem más liviano. Ahí deja, en el orden en que
    los recogió, los ítems que entran. Si le queda carga, busca la próxima
    zona con lugar desde donde está, y así hasta dejar todo. Cada búsqueda
    es un solo BFS hacia las celdas de acceso de todas esas zonas a la vez.

    Complejidad: con k paradas y d descargas, cada tramo es una búsqueda
    O(V + E), así que el total es O((k + d) * (V + E)). La estrategia B hace
    una sola búsqueda por paso porque busca hacia todas las paradas
    pendientes a la vez.

    Raises:
        ValueError: Si la estrategia o el buscador no existen, la wave está
                    vacía, el inicio no es una celda de pasillo, la zona no
                    tiene celdas de acceso, alguna parada es inalcanzable
                    respetando los sentidos de circulación o ninguna zona
                    tiene lugar para lo que queda por descargar.
    """
    if estrategia not in ESTRATEGIAS:
        raise ValueError(f"Estrategia desconocida '{estrategia}'. Opciones: {ESTRATEGIAS}")
    if buscador not in BUSCADORES:
        raise ValueError(f"Buscador desconocido '{buscador}'. Opciones: {BUSCADORES}")
    # items_to_route: subconjunto de ítems a planificar (todos o solo los del picker)
    items_to_route = items if items is not None else wave.get_items()
    if len(items_to_route) == 0:
        raise ValueError(f"La wave '{wave.wave_id}' no tiene ítems para planificar.")

    inicio_ms = time.perf_counter()
    stats = {"nodos_expandidos": 0}

    if inicio is not None:
        actual = tuple(inicio)
        if not graph.has_node(actual):
            raise ValueError(f"La celda de inicio {actual} no es una celda de pasillo.")
    else:
        if zone is None:
            zone = default_dispatch_zone(warehouse)
        acceso = dispatch_access_cells(zone, warehouse, graph)
        if len(acceso) == 0:
            raise ValueError(f"La zona '{zone.zone_id}' no tiene celdas de pasillo adyacentes.")
        actual = acceso[0]

    path = [actual]
    paradas = []
    carga = []    # ítems recogidos, en el orden en que se recogen
    tiempo_recogida = 0
    pendientes = _wave_stops_from_items(items_to_route, warehouse, graph)

    # Ida: un tramo por parada hasta que no quede ninguna pendiente.
    while len(pendientes) > 0:
        destinos = _next_targets(pendientes, estrategia, warehouse)
        tramo, distancia, llegada = _search(graph, actual, destinos, buscador, stats)

        if llegada is None:
            faltan = []
            for parada in pendientes:
                for product_id in parada.product_ids:
                    faltan.append(product_id)
            raise ValueError(
                f"Desde {actual} no se puede llegar a los productos {faltan} "
                f"respetando los sentidos de circulación."
            )

        # tramo[0] es la celda donde ya estamos; no la repetimos.
        for celda in tramo[1:]:
            path.append(celda)
        actual = llegada

        atendidas = _served_stops(pendientes, estrategia, llegada)
        recogidos = []
        for parada in atendidas:
            for product_id in parada.product_ids:
                recogidos.append(product_id)
        paradas.append((llegada, recogidos))

        # Los ítems de esos productos pasan a la carga, en el orden de la wave.
        mayor_altura = 0
        for item in items_to_route:
            if item.product.product_id in recogidos:
                if item.product.costo_altura() > mayor_altura:
                    mayor_altura = item.product.costo_altura()
                # Evitar duplicados en carga (comparación por identidad, ya que
                # OrderItem no implementa __eq__).
                ya_esta = False
                for otro in carga:
                    if otro is item:
                        ya_esta = True
                        break
                if not ya_esta:
                    carga.append(item)
        # Tiempo quieto en esta parada: igual que en la simulación.
        tiempo_recogida = tiempo_recogida + 1 + mayor_altura

        quedan = []
        for parada in pendientes:
            if parada not in atendidas:
                quedan.append(parada)
        pendientes = quedan

    # Vuelta: descargar en la zona más cercana con lugar, repartiendo si hace falta.
    vuelta, descargas = plan_unloading(warehouse, graph, actual, carga, buscador, stats)
    for celda in vuelta[1:]:
        path.append(celda)

    tiempo_ms = (time.perf_counter() - inicio_ms) * 1000
    return RouteResult(
        estrategia, buscador, path, paradas, descargas, stats["nodos_expandidos"], tiempo_ms,
        tiempo_recogida,
    )


def compare_strategies(
    wave: Wave,
    warehouse: Warehouse,
    graph: Graph,
    buscador: str = "bfs",
    zone: DispatchZone | None = None,
    inicio: tuple[int, int] | None = None,
) -> dict[str, RouteResult]:
    """
    Ejecuta todas las estrategias sobre la misma wave (§10) usando un buscador dado.

    Returns:
        {estrategia: RouteResult}
    """
    resultados = {}
    for estrategia in ESTRATEGIAS:
        resultados[estrategia] = plan_route(
            wave, warehouse, graph, estrategia, buscador, zone, inicio
        )
    return resultados


def compare_all_combinations(
    wave: Wave,
    warehouse: Warehouse,
    graph: Graph,
    zone: DispatchZone | None = None,
    inicio: tuple[int, int] | None = None,
) -> list[RouteResult]:
    """
    Ejecuta todas las combinaciones posibles de estrategias y algoritmos
    sobre la misma wave (Cercanía con BFS, Cercanía con A*, Orden con BFS,
    Orden con A*).

    Returns:
        Lista de RouteResult con las 4 combinaciones.
    """
    resultados = []
    for estrategia in ESTRATEGIAS:
        for buscador in BUSCADORES:
            resultado = plan_route(
                wave, warehouse, graph, estrategia, buscador, zone, inicio
            )
            resultados.append(resultado)
    return resultados


# ===========================================================================
# 5. Validación: todo producto se puede alcanzar
# ===========================================================================

def _reverse_graph(graph: Graph) -> Graph:
    """
    Grafo con todas las aristas dadas vuelta: si en graph hay u -> v, en el
    nuevo hay v -> u.

    Sirve para saber desde qué celdas se puede LLEGAR a un lugar: un BFS en
    el grafo invertido que arranca en ese lugar encuentra justamente esas
    celdas.

    Complejidad: O(V + E).
    """
    invertido = Graph(directed=True)
    for u in graph.nodes():
        invertido.add_node(u)
    for u in graph.nodes():
        for v in graph.neighbors(u):
            invertido.add_edge(v, u, graph.weight(u, v))
    return invertido


def validate_reachability(
    warehouse: Warehouse,
    graph: Graph,
    zone: DispatchZone | None = None,
) -> None:
    """
    Controla que cada producto se pueda ir a buscar y traer: tiene que
    haber al menos una celda de recogida a la que se llegue desde la zona de
    despacho y desde la que se pueda volver a la zona, respetando los
    sentidos de los pasillos.

    Cómo lo hace (dos BFS que arrancan desde todas las celdas de acceso de
    la zona a la vez):
        ida    : BFS en el grafo normal   -> celdas a las que se LLEGA desde la zona.
        vuelta : BFS en el grafo invertido -> celdas desde las que se VUELVE a la zona.
    Una celda de recogida sirve si aparece en los dos resultados.

    Complejidad: O(V + E) por los dos BFS, más O(1) por cada celda de
    recogida de cada producto.

    Raises:
        ValueError: Si no hay zona de despacho, la zona no tiene celdas de
                    acceso o hay productos que no se pueden alcanzar.
    """
    if zone is None:
        zone = default_dispatch_zone(warehouse)
        zonas_a_validar = outbound_dispatch_zones(warehouse)
    else:
        zonas_a_validar = [zone]

    acceso = dispatch_access_cells(zone, warehouse, graph)
    if len(acceso) == 0:
        raise ValueError(
            f"La zona de despacho '{zone.zone_id}' no tiene ninguna celda de pasillo al lado."
        )

    ida = bfs_distances(graph, set(acceso))
    vuelta = bfs_distances(_reverse_graph(graph), set(acceso))

    for otra_zona in zonas_a_validar:
        if otra_zona.zone_id == zone.zone_id:
            continue
        acceso_otra = dispatch_access_cells(otra_zona, warehouse, graph)
        if not any(c in ida and c in vuelta for c in acceso_otra):
            raise ValueError(
                f"La zona de despacho '{otra_zona.zone_id}' no tiene conexión "
                f"de ida y vuelta con '{zone.zone_id}'."
            )

    inalcanzables = []
    for product_id in sorted(warehouse.products):
        product = warehouse.products[product_id]
        alcanzable = False
        for celda in pickup_cells(product, warehouse, graph):
            if celda in ida and celda in vuelta:
                alcanzable = True
                break    # con una celda que sirva alcanza
        if not alcanzable:
            inalcanzables.append(product_id)

    if len(inalcanzables) > 0:
        raise ValueError(
            f"Desde la zona de despacho '{zone.zone_id}' no se puede ir a buscar "
            f"y volver con estos productos: {', '.join(inalcanzables)}."
        )


# ===========================================================================
# 6. Camino alternativo (para esquivar a otros pickers)
# ===========================================================================

def graph_without(graph: Graph, cells: set[tuple[int, int]]) -> Graph:
    """
    Copia del grafo sin las celdas indicadas (por ejemplo, las que ocupan
    otros pickers). Un BFS en esta copia encuentra un camino que las esquiva.

    Complejidad: O(V + E).
    """
    nuevo = Graph(directed=True)
    for u in graph.nodes():
        if u not in cells:
            nuevo.add_node(u)
    for u in graph.nodes():
        if u in cells:
            continue
        for v in graph.neighbors(u):
            if v not in cells:
                nuevo.add_edge(u, v, graph.weight(u, v))
    return nuevo
