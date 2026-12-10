import 'package:flutter/material.dart';

class AquaPlantsFooter extends StatelessWidget {
  const AquaPlantsFooter({super.key});

  static const String appVersion = 'v2.0.0 — AquaBrain II';
  static const Color verdeOscuro = Color(0xFF006633);
  static const Color verdeTop = Color(0xFF00753A);

  static void mostrarAcercaDe(BuildContext context) {
    showDialog(
      context: context,
      builder: (ctx) => AlertDialog(
        shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(16)),
        title: const Row(
          children: [
            Icon(Icons.water_drop, color: verdeOscuro),
            SizedBox(width: 8),
            Expanded(
              child: Text(
                'Acerca de AquaPlants',
                style: TextStyle(
                  color: verdeOscuro,
                  fontWeight: FontWeight.bold,
                  fontSize: 18,
                ),
              ),
            ),
          ],
        ),
        content: const Column(
          mainAxisSize: MainAxisSize.min,
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            Text('Versión: $appVersion', style: TextStyle(fontWeight: FontWeight.bold)),
            SizedBox(height: 8),
            Text(
              'Plataforma AeroHidropónica IoT compatible con AquaBrain II '
              '(Ultrasonido, Temperatura/Humedad Ambiente, GPS y hasta 6 sensores externos por Jack).',
              style: TextStyle(fontSize: 13),
            ),
            Divider(height: 20),
            Text('Elaborado por:', style: TextStyle(fontWeight: FontWeight.bold, color: verdeOscuro)),
            SizedBox(height: 4),
            Text(
              '• Gabriel Benjamín Nicolás Villa Espinoza\n'
              '• Ismael Alexander Taipe Martínez\n'
              '• Sebastián Gabriel Ramírez Basáez',
              style: TextStyle(fontSize: 12),
            ),
            SizedBox(height: 8),
            Text(
              'INACAP Sede Santiago Centro (2026)',
              style: TextStyle(fontSize: 11, color: Colors.grey),
            ),
          ],
        ),
        actions: [
          TextButton(
            onPressed: () => Navigator.of(ctx).pop(),
            child: const Text('Cerrar', style: TextStyle(color: verdeOscuro, fontWeight: FontWeight.bold)),
          ),
        ],
      ),
    );
  }

  @override
  Widget build(BuildContext context) {
    return Container(
      width: double.infinity,
      padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 6),
      decoration: BoxDecoration(
        color: Colors.white,
        border: Border(top: BorderSide(color: Colors.grey.shade300)),
      ),
      child: Row(
        mainAxisAlignment: MainAxisAlignment.spaceBetween,
        children: [
          const Expanded(
            child: Text(
              'AquaPlants $appVersion · Elaborado por Villa, Taipe y Ramírez',
              style: TextStyle(fontSize: 10.5, color: Colors.black54),
              overflow: TextOverflow.ellipsis,
            ),
          ),
          GestureDetector(
            onTap: () => mostrarAcercaDe(context),
            child: const Padding(
              padding: EdgeInsets.only(left: 8),
              child: Text(
                'Acerca de',
                style: TextStyle(
                  fontSize: 11,
                  color: verdeOscuro,
                  fontWeight: FontWeight.bold,
                  decoration: TextDecoration.underline,
                ),
              ),
            ),
          ),
        ],
      ),
    );
  }
}