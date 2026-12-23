# Pilas

Una pila es una estructura de datos donde el último elemento que entra es el primero que sale. A ese orden se le llama LIFO.

- Push: añade un elemento a la cima de la pila.
- Pop: quita el elemento de la cima y devuelve su valor.
- Peek: devuelve el valor de la cima sin quitarlo.

En una pila no se puede llegar a los elementos de abajo sin quitar antes los que están encima. Por eso buscar un valor cuesta O(n), mientras que añadir o quitar cuesta O(1).

El navegador usa una pila para el botón de volver: cada página que visitas queda encima de la anterior.

# Recursividad

La recursividad es la técnica en la que una función se llama a sí misma con un problema más pequeño. Toda función recursiva necesita un caso base, que es la condición en la que deja de llamarse.

Cada llamada ocupa un marco en la pila de llamadas. Si no hay caso base, la memoria de esa pila se termina y el programa falla con un desbordamiento de pila.

# Colas

Una cola es una estructura de datos donde el primer elemento que entra es el primero que sale. A ese orden se le llama FIFO.

- Enqueue: añade un elemento al final de la cola.
- Dequeue: quita el elemento que está al frente.

Si una cola se guarda en un arreglo simple, quitar el primer elemento obliga a mover todos los demás. Una cola circular evita ese movimiento porque guarda dónde empieza y dónde termina.

Una impresora compartida atiende los documentos con una cola, para que el orden de llegada se respete.
