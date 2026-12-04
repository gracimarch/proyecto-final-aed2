"""
models/product.py

Un producto guardado en un rack del warehouse (consigna §4).
"""


class Product:
    """
    Representa un producto almacenado en el Warehouse.

    Atributos:
        product_id          (str)   : Identificador único del producto.
        name                (str)   : Nombre descriptivo del producto.
        rack_id             (str)   : Identificador del rack que contiene al producto.
        location            (list)  : Posición [x, y, z] dentro del rack.
                                      x e y son la celda del rack en el plano;
                                      z >= 1 es el nivel (altura) dentro del rack.
        cantidad_disponible (int)   : Stock disponible en esa posición.
        peso_kg             (float) : Peso por unidad, en kilogramos.
    """

    def __init__(
        self,
        product_id: str,
        name: str,
        rack_id: str,
        location: list[int],
        cantidad_disponible: int,
        peso_kg: float,
    ):
        if isinstance(cantidad_disponible, bool) or not isinstance(cantidad_disponible, int) or cantidad_disponible < 0:
            raise ValueError(f"El stock debe ser un entero no negativo: {cantidad_disponible}")
        if len(location) != 3 or any(isinstance(c, bool) or not isinstance(c, int) for c in location):
            raise ValueError(f"La ubicación debe ser una lista de 3 enteros [x, y, z]: {location}")
        if location[2] < 1:
            raise ValueError(f"El nivel z debe ser >= 1: {location[2]}")
        if isinstance(peso_kg, bool) or not isinstance(peso_kg, (int, float)) or peso_kg <= 0:
            raise ValueError(f"El peso debe ser positivo: {peso_kg}")

        self.product_id = product_id
        self.name = name
        self.rack_id = rack_id
        self.location = list(location)   # copia propia: [x, y, z]
        self.cantidad_disponible = cantidad_disponible
        self.peso_kg = peso_kg

    # ------------------------------------------------------------------
    # Acceso a la ubicación
    #
    # @property permite escribir product.x en lugar de product.location[0].
    # Se usa como un atributo (sin paréntesis), pero se calcula al leerlo.
    # ------------------------------------------------------------------

    @property
    def x(self) -> int:
        return self.location[0]

    @property
    def y(self) -> int:
        return self.location[1]

    @property
    def z(self) -> int:
        return self.location[2]

    def costo_altura(self) -> int:
        """
        Ticks extra que tarda el picker en recoger el producto por estar en
        altura: 0 en el piso (z = 1), 1 en z = 2, 2 en z = 3, etc.

        Es la única fórmula de altura del proyecto: la usan el wave_manager
        (para medir qué tan "lejos" está un ítem), la simulación (cuánto
        tiempo se queda quieto el picker al recoger) y el routing (tiempo
        estimado del recorrido).

        Es un costo de la PARADA, no del camino entre celdas. Por eso no se
        guarda en la tabla de distancias del wave_manager: además, z puede
        cambiar (ver drop_z), y la distancia de pasillo no.
        """
        return self.z - 1

    def drop_z(self) -> None:
        """
        Baja el producto un nivel (z - 1). Se usa cuando se retira el
        producto que estaba justo debajo en la misma celda del rack.
        """
        if self.location[2] <= 1:
            raise ValueError(
                f"El producto '{self.product_id}' ya se encuentra en el nivel z=1."
            )
        self.location[2] = self.location[2] - 1

    # ------------------------------------------------------------------
    # Stock
    # ------------------------------------------------------------------

    def reduce_stock(self, quantity: int) -> None:
        """
        Descuenta quantity unidades del stock.

        Raises:
            ValueError: Si la cantidad no es positiva o supera el stock.
        """
        if quantity <= 0:
            raise ValueError("La cantidad debe ser positiva.")
        if quantity > self.cantidad_disponible:
            raise ValueError(
                f"Stock insuficiente para '{self.name}': "
                f"disponible={self.cantidad_disponible}, solicitado={quantity}"
            )
        self.cantidad_disponible = self.cantidad_disponible - quantity

    # ------------------------------------------------------------------
    # Serialización
    # ------------------------------------------------------------------

    def to_dict(self) -> dict:
        """Devuelve el producto como diccionario, en el formato del escenario JSON."""
        return {
            "id": self.product_id,
            "nombre": self.name,
            "rack_id": self.rack_id,
            "ubicacion": {
                "x": self.location[0],
                "y": self.location[1],
                "z": self.location[2],
            },
            "cantidad_disponible": self.cantidad_disponible,
            "peso_kg": self.peso_kg,
        }

    # El tipo de retorno va entre comillas porque la clase todavía se está
    # definiendo en este punto (Python no la conoce hasta terminar la clase).
    @classmethod
    def from_dict(cls, data: dict) -> "Product":
        """
        Crea un Product a partir de un diccionario del escenario JSON.

        @classmethod significa que se llama sobre la clase, no sobre un
        objeto: Product.from_dict(datos). "cls" es la clase Product.
        """
        ubicacion = data["ubicacion"]
        return cls(
            product_id=data["id"],
            name=data["nombre"],
            rack_id=data["rack_id"],
            location=[ubicacion["x"], ubicacion["y"], ubicacion["z"]],
            cantidad_disponible=data["cantidad_disponible"],
            peso_kg=data["peso_kg"],
        )

    def __repr__(self) -> str:
        # __repr__ define cómo se muestra el objeto al imprimirlo.
        return (
            f"Product(id='{self.product_id}', name='{self.name}', "
            f"rack_id='{self.rack_id}', location={self.location}, "
            f"stock={self.cantidad_disponible}, peso_kg={self.peso_kg})"
        )
