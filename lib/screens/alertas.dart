import 'package:flutter/material.dart';
import '../services/api_service.dart';

class AlertasScreen extends StatefulWidget {
  const AlertasScreen({super.key});

  @override
  State<AlertasScreen> createState() => _AlertasScreenState();
}

class _AlertasScreenState extends State<AlertasScreen> {
  final ApiService _apiService = ApiService();
  List<dynamic> _alertas = [];
  bool _isLoading = true;

  @override
  void initState() {
    super.initState();
    _cargarAlertas();
  }

  Future<void> _cargarAlertas() async {
    final datos = await _apiService.getAlertas();
    if (mounted) {
      setState(() {
        _alertas = datos;
        _isLoading = false;
      });
    }
  }

  Future<void> _marcarComoLeida(int id, int index) async {
    setState(() {
      _alertas.removeAt(index);
    });
    await _apiService.resolverAlerta(id);
  }

  void _mostrarModalReporteFalla() {
    String tipoIncidencia = 'TECNICA';
    String motivoSeleccionado = 'Fuga de agua o bomba detenida';
    final TextEditingController detalleController = TextEditingController();
    bool enviando = false;

    showModalBottomSheet(
      context: context,
      isScrollControlled: true,
      shape: const RoundedRectangleBorder(
        borderRadius: BorderRadius.vertical(top: Radius.circular(20)),
      ),
      builder: (modalContext) {
        return StatefulBuilder(
          builder: (context, setModalState) {
            return Padding(
              padding: EdgeInsets.only(
                left: 20,
                right: 20,
                top: 20,
                bottom: MediaQuery.of(context).viewInsets.bottom + 20,
              ),
              child: Column(
                mainAxisSize: MainAxisSize.min,
                crossAxisAlignment: CrossAxisAlignment.start,
                children: [
                  const Text(
                    'Reportar Incidencia AquaBrain II',
                    style: TextStyle(
                      fontSize: 18,
                      fontWeight: FontWeight.bold,
                      color: Color(0xFF006633),
                    ),
                  ),
                  const SizedBox(height: 12),
                  DropdownButtonFormField<String>(
                    value: tipoIncidencia,
                    decoration: InputDecoration(
                      labelText: 'Canal de Incidencia',
                      border: OutlineInputBorder(
                        borderRadius: BorderRadius.circular(12),
                      ),
                    ),
                    items: const [
                      DropdownMenuItem(
                        value: 'TECNICA',
                        child: Text('Falla Técnica (Sensores / Bombas)'),
                      ),
                      DropdownMenuItem(
                        value: 'PRODUCCION',
                        child: Text('Producción (Cultivo / Nutrientes)'),
                      ),
                    ],
                    onChanged: (val) {
                      if (val != null) {
                        setModalState(() => tipoIncidencia = val);
                      }
                    },
                  ),
                  const SizedBox(height: 12),
                  RadioGroup<String>(
                    groupValue: motivoSeleccionado,
                    onChanged: (value) {
                      if (value != null) {
                        setModalState(() => motivoSeleccionado = value);
                      }
                    },
                    child: const Column(
                      mainAxisSize: MainAxisSize.min,
                      children: [
                        RadioListTile<String>(
                          title: Text('Fuga de agua o bomba detenida'),
                          value: 'Fuga de agua o bomba detenida',
                          dense: true,
                        ),
                        RadioListTile<String>(
                          title: Text('Sensor descalibrado o sin señal'),
                          value: 'Sensor descalibrado o sin señal',
                          dense: true,
                        ),
                        RadioListTile<String>(
                          title: Text('Problema en cultivo o nutrientes'),
                          value: 'Problema en cultivo o nutrientes',
                          dense: true,
                        ),
                        RadioListTile<String>(
                          title: Text('Otro'),
                          value: 'Otro',
                          dense: true,
                        ),
                      ],
                    ),
                  ),
                  if (motivoSeleccionado == 'Otro') ...[
                    const SizedBox(height: 8),
                    TextField(
                      controller: detalleController,
                      maxLines: 3,
                      decoration: InputDecoration(
                        labelText: 'Describe qué está ocurriendo',
                        border: OutlineInputBorder(
                          borderRadius: BorderRadius.circular(12),
                        ),
                      ),
                    ),
                  ],
                  const SizedBox(height: 16),
                  SizedBox(
                    width: double.infinity,
                    height: 48,
                    child: ElevatedButton(
                      style: ElevatedButton.styleFrom(
                        backgroundColor: const Color(0xFF006633),
                        shape: RoundedRectangleBorder(
                          borderRadius: BorderRadius.circular(12),
                        ),
                      ),
                      onPressed: enviando
                          ? null
                          : () async {
                              if (motivoSeleccionado == 'Otro' &&
                                  detalleController.text.trim().isEmpty) {
                                ScaffoldMessenger.of(this.context).showSnackBar(
                                  const SnackBar(
                                    content: Text('Por favor describe el problema.'),
                                  ),
                                );
                                return;
                              }

                              setModalState(() => enviando = true);
                              final exito = await _apiService.reportarFalla(
                                motivoSeleccionado,
                                detalleController.text.trim(),
                                tipoIncidencia: tipoIncidencia,
                              );

                              if (modalContext.mounted) {
                                Navigator.pop(modalContext);
                              }

                              if (!mounted) return;
                              ScaffoldMessenger.of(this.context).showSnackBar(
                                SnackBar(
                                  content: Text(
                                    exito
                                        ? 'Incidencia enviada correctamente.'
                                        : 'No se pudo enviar el reporte. Intenta nuevamente.',
                                  ),
                                  backgroundColor: exito
                                      ? const Color(0xFF006633)
                                      : Colors.red,
                                ),
                              );
                            },
                      child: enviando
                          ? const SizedBox(
                              height: 22,
                              width: 22,
                              child: CircularProgressIndicator(
                                color: Colors.white,
                                strokeWidth: 2,
                              ),
                            )
                          : const Text(
                              'Enviar Reporte',
                              style: TextStyle(
                                color: Colors.white,
                                fontWeight: FontWeight.bold,
                                fontSize: 16,
                              ),
                            ),
                    ),
                  ),
                ],
              ),
            );
          },
        );
      },
    ).whenComplete(detalleController.dispose);
  }

  @override
  Widget build(BuildContext context) {
    return Scaffold(
      backgroundColor: Colors.grey[100],
      appBar: AppBar(
        title: const Text(
          'Centro de Alertas',
          style: TextStyle(color: Colors.white, fontWeight: FontWeight.bold),
        ),
        backgroundColor: const Color(0xFF006633),
        elevation: 0,
        actions: [
          IconButton(
            icon: const Icon(Icons.refresh, color: Colors.white),
            onPressed: _cargarAlertas,
          ),
        ],
      ),
      floatingActionButton: FloatingActionButton.extended(
        onPressed: _mostrarModalReporteFalla,
        backgroundColor: const Color(0xFF006633),
        icon: const Icon(Icons.build_circle_outlined, color: Colors.white),
        label: const Text(
          'Reportar Incidencia',
          style: TextStyle(color: Colors.white, fontWeight: FontWeight.bold),
        ),
      ),
      body: _isLoading
          ? const Center(child: CircularProgressIndicator())
          : RefreshIndicator(
              onRefresh: _cargarAlertas,
              child: _alertas.isEmpty
                  ? ListView(
                      physics: const AlwaysScrollableScrollPhysics(),
                      children: const [
                        SizedBox(height: 250),
                        Center(
                          child: Text(
                            'Todo tranquilo. No hay alertas.',
                            style: TextStyle(fontSize: 16, color: Colors.grey),
                          ),
                        ),
                      ],
                    )
                  : ListView.builder(
                      physics: const AlwaysScrollableScrollPhysics(),
                      padding: const EdgeInsets.only(
                        left: 16,
                        right: 16,
                        top: 16,
                        bottom: 80,
                      ),
                      itemCount: _alertas.length,
                      itemBuilder: (context, index) {
                        final alerta = _alertas[index];
                        return Card(
                          elevation: 2,
                          margin: const EdgeInsets.only(bottom: 12),
                          shape: RoundedRectangleBorder(
                            borderRadius: BorderRadius.circular(12),
                          ),
                          child: ListTile(
                            contentPadding: const EdgeInsets.all(16),
                            leading: CircleAvatar(
                              backgroundColor: Colors.red[50],
                              child: const Icon(
                                Icons.warning_amber_rounded,
                                color: Colors.red,
                              ),
                            ),
                            title: Text(
                              alerta['mensaje'],
                              style: const TextStyle(fontWeight: FontWeight.bold),
                            ),
                            trailing: IconButton(
                              icon: const Icon(
                                Icons.check_circle_outline,
                                color: Color(0xFF006633),
                                size: 30,
                              ),
                              onPressed: () =>
                                  _marcarComoLeida(alerta['id'], index),
                            ),
                          ),
                        );
                      },
                    ),
            ),
    );
  }
}